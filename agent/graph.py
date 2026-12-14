import asyncio
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from math import inf
from os import getenv
from time import monotonic
from typing import Annotated, NotRequired, Self, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from memory.context import parse_order_lookup, requests_human
from schemas.agent_decision import AgentDecision, AgentScene
from schemas.messages import NonBlankString

from .l1_triage import check_outbound_safety
from .retrieval import KnowledgeEntry, retrieve_knowledge
from .tools import OrderLookup, OrderLookupRequest, OrderLookupResult, OrderLookupScope, SupportEvidence


class AgentTurn(BaseModel):
    """A turn created by the service after it resolves the conversation and identity."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    conversation_id: UUID
    shop_id: NonBlankString
    product_id: NonBlankString | None = None
    verified_customer_id: NonBlankString | None = None
    awaiting_order_choice: bool = False
    return_policy: SupportEvidence | None = None
    recent_history: tuple[dict[str, str], ...] = ()
    buyer_slots: dict[str, str] = Field(default_factory=dict)
    buyer_image_summary: str | None = None
    received_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))
    deadline: AwareDatetime | None = None


@dataclass(frozen=True)
class AgentLimits:
    turn_seconds: float = 10.0
    tool_seconds: float = 2.0
    model_seconds: float = 4.0
    input_tokens: int = 8000
    output_tokens: int = 1000

    @classmethod
    def from_env(cls) -> Self:
        defaults = cls()
        model_key = "BUSSINESS_AGENT_MODEL_TIMEOUT_SECONDS"
        turn_key = "BUSSINESS_AGENT_TURN_TIMEOUT_SECONDS"
        message = f"{model_key} and {turn_key} must satisfy 0 < model timeout < turn timeout."
        try:
            model_seconds = float(getenv(model_key, str(defaults.model_seconds)))
            turn_seconds = float(getenv(turn_key, str(defaults.turn_seconds)))
        except ValueError as error:
            raise ValueError(message) from error
        if not 0 < model_seconds < turn_seconds < inf:
            raise ValueError(message)
        return cls(model_seconds=model_seconds, turn_seconds=turn_seconds)


@dataclass(frozen=True)
class ModelRequest:
    system_prompt: str
    user_content: str
    max_output_tokens: int


@dataclass(frozen=True)
class ModelResult:
    payload: str | Mapping[str, object]
    output_tokens: int
    input_tokens: int | None = None


class AgentInput(TypedDict):
    turn: AgentTurn


class AgentOutput(TypedDict):
    decision: AgentDecision
    evidence: NotRequired[tuple[SupportEvidence, ...]]


class AgentState(AgentInput):
    scene: NotRequired[AgentScene]
    deadline: NotRequired[float]
    evidence: NotRequired[tuple[SupportEvidence, ...]]
    model_result: NotRequired[ModelResult]
    decision: NotRequired[AgentDecision]
    handoff_reason: NotRequired[str]
    order_request: NotRequired[OrderLookupRequest]


RETURN_POLICY_TERMS = ("退货", "寄回", "退回商品", "退换")
_AFTER_SALE_TERMS = (*RETURN_POLICY_TERMS, "退款", "售后", "换货")
_ORDER_TERMS = ("订单", "物流", "快递", "发货", "出库", "揽收", "签收", "运单", "尾号", "送到")


def _route_scene(turn: AgentTurn, order_request: OrderLookupRequest) -> AgentScene:
    if any(term in turn.text for term in _AFTER_SALE_TERMS):
        return "after_sale"
    if order_request.suffix or order_request.use_current_order or any(term in turn.text for term in _ORDER_TERMS):
        return "in_sale"
    return "pre_sale"


async def _run_with_deadline[T](
    call: Callable[[], Awaitable[T]], deadline: float, call_seconds: float
) -> T:
    started_at = monotonic()
    call_deadline = min(deadline, started_at + call_seconds)
    if call_deadline <= started_at:
        raise TimeoutError
    result = await asyncio.wait_for(call(), timeout=call_deadline - started_at)
    if monotonic() >= call_deadline:
        raise TimeoutError
    return result


def build_agent_graph(
    generate_decision: Callable[[ModelRequest], Awaitable[ModelResult]],
    *,
    count_input_tokens: Callable[[ModelRequest], int],
    knowledge: Iterable[KnowledgeEntry] = (),
    load_knowledge: Callable[[AgentTurn, AgentScene], tuple[str | None, Iterable[KnowledgeEntry]] | None] | None = None,
    lookup_order: OrderLookup | None = None,
    limits: AgentLimits = AgentLimits(),
):
    """Build the decision graph with server-selected tools and an injected model adapter."""
    entries = tuple(knowledge)
    prompt_dir = files("agent").joinpath("prompts")
    global_prompt = prompt_dir.joinpath("global.md").read_text(encoding="utf-8")
    prompts = {
        scene: global_prompt + "\n\n" + prompt_dir.joinpath(f"{scene}.md").read_text(encoding="utf-8")
        for scene in ("pre_sale", "in_sale", "after_sale")
    }

    def route(state: AgentState) -> dict:
        turn = state["turn"]
        now = datetime.now(UTC)
        if turn.deadline is None:
            elapsed = max(0.0, (now - turn.received_at).total_seconds())
            remaining = limits.turn_seconds - elapsed
        else:
            remaining = (turn.deadline - now).total_seconds()
        deadline = monotonic() + remaining
        order_request = parse_order_lookup(turn.text, allow_bare_suffix=turn.awaiting_order_choice)
        update = {"scene": _route_scene(turn, order_request), "deadline": deadline, "order_request": order_request}
        if deadline <= monotonic():
            update["handoff_reason"] = "本轮接待已超过处理时限"
        elif requests_human(turn.text):
            update["handoff_reason"] = "顾客要求人工处理，请核对本轮消息中的具体诉求"
        return update

    def load_context(state: AgentState) -> dict:
        if monotonic() >= state["deadline"]:
            return {"handoff_reason": "本轮接待已超过处理时限"}
        turn = state["turn"]
        effective_product_id = turn.product_id
        candidate_entries = entries
        if load_knowledge is not None:
            loaded = load_knowledge(turn, state["scene"])
            if loaded is not None:
                effective_product_id, candidate_entries = loaded
        knowledge_matches = retrieve_knowledge(
            turn.text, candidate_entries, shop_id=turn.shop_id, product_id=effective_product_id, scene=state["scene"]
        )
        evidence = tuple(
            SupportEvidence(evidence_id=entry.evidence_id, text=entry.text, source=entry.source)
            for entry in knowledge_matches
        )
        if state["scene"] == "after_sale" and turn.return_policy is not None:
            evidence += (turn.return_policy,)
        return {"evidence": evidence}

    async def order_tool(state: AgentState) -> dict:
        if monotonic() >= state["deadline"]:
            return {"handoff_reason": "本轮接待已超过处理时限"}
        turn = state["turn"]
        if turn.verified_customer_id is None:
            return {"handoff_reason": "顾客身份尚未验证，请核验订单查询权限"}
        if lookup_order is None:
            return {"handoff_reason": "订单查询暂不可用，请核实订单状态"}

        scope = OrderLookupScope(
            conversation_id=turn.conversation_id, shop_id=turn.shop_id, customer_id=turn.verified_customer_id
        )
        request = state["order_request"]
        try:
            result = await _run_with_deadline(
                lambda: lookup_order(scope, request), state["deadline"], limits.tool_seconds
            )
            result = OrderLookupResult.model_validate(result)
        except TimeoutError:
            return {"handoff_reason": "订单查询超时，请核实订单和物流状态"}
        except Exception:
            return {"handoff_reason": "订单查询失败，请核实订单和物流状态"}

        if not result.evidence:
            return {"handoff_reason": "当前没有可用订单证据，请核实订单和物流状态"}
        if result.candidate_suffixes:
            choices = "、".join(dict.fromkeys(result.candidate_suffixes))
            decision = AgentDecision(
                scene="in_sale",
                action="clarify",
                text=f"请回复要查询的订单尾号：{choices}。",
                evidence_ids=[entry.evidence_id for entry in result.evidence],
            )
            return {"evidence": result.evidence, "decision": decision}
        return {"evidence": result.evidence}

    async def generate(state: AgentState) -> dict:
        if monotonic() >= state["deadline"]:
            return {"handoff_reason": "本轮接待已超过处理时限"}
        turn = state["turn"]
        user_payload: dict[str, object] = {
            "scene": state["scene"],
            "customer_message": turn.text,
            "evidence": [item.model_dump() for item in state["evidence"]],
        }
        if turn.recent_history:
            user_payload["recent_history"] = list(turn.recent_history)
        if turn.buyer_slots:
            user_payload["buyer_slots"] = turn.buyer_slots
        if turn.buyer_image_summary:
            user_payload["buyer_image_summary"] = turn.buyer_image_summary
        request = ModelRequest(
            system_prompt=prompts[state["scene"]],
            user_content=json.dumps(user_payload, ensure_ascii=False),
            max_output_tokens=limits.output_tokens,
        )
        try:
            input_tokens = count_input_tokens(request)
            if not 0 <= input_tokens <= limits.input_tokens:
                return {"handoff_reason": "本轮输入超过模型额度，请人工处理"}
            result = await _run_with_deadline(
                lambda: generate_decision(request), state["deadline"], limits.model_seconds
            )
        except TimeoutError:
            return {"handoff_reason": "模型回复超时，请人工处理"}
        except Exception:
            return {"handoff_reason": "模型调用失败，请人工处理"}
        return {"model_result": result}

    def validate(state: AgentState) -> dict:
        if monotonic() >= state["deadline"]:
            return {"handoff_reason": "本轮接待已超过处理时限"}
        result = state["model_result"]
        if result.input_tokens is not None and not 0 <= result.input_tokens <= limits.input_tokens:
            return {"handoff_reason": "实际模型输入超过本轮额度，请人工处理"}
        if not 0 <= result.output_tokens <= limits.output_tokens:
            return {"handoff_reason": "模型输出超过本轮额度，请人工处理"}
        try:
            if isinstance(result.payload, str):
                decision = AgentDecision.model_validate_json(result.payload)
            else:
                decision = AgentDecision.model_validate(result.payload)
        except ValidationError:
            return {"handoff_reason": "模型输出格式无效，请人工核实"}

        if decision.scene != state["scene"]:
            return {"handoff_reason": "模型返回的场景与本轮路由不一致，请人工核实"}
        known_ids = {item.evidence_id for item in state["evidence"]}
        if set(decision.evidence_ids) - known_ids or (decision.action == "reply" and not decision.evidence_ids):
            return {"handoff_reason": "回复缺少本轮授权证据，请人工核实"}
        if decision.text:
            safety = check_outbound_safety(decision.text)
            if safety.blocked:
                return {"handoff_reason": safety.reason or "出站内容命中安全拦截红线，请人工核实"}
        return {"decision": decision}

    def handoff(state: AgentState) -> dict:
        reason = state.get("handoff_reason", "本轮接待已超过处理时限")
        return {"decision": AgentDecision(scene=state["scene"], action="handoff", handoff_reason=reason)}

    def after_tool(state: AgentState) -> str:
        if "handoff_reason" in state or monotonic() >= state["deadline"]:
            return "handoff"
        return END if "decision" in state else "generate"

    def after_context(state: AgentState) -> str:
        if "handoff_reason" in state:
            return "handoff"
        return "order_tool" if state["scene"] == "in_sale" else "generate"

    graph = StateGraph(AgentState, input_schema=AgentInput, output_schema=AgentOutput)
    graph.add_node("route", route)
    graph.add_node("load_context", load_context)
    graph.add_node("order_tool", order_tool)
    graph.add_node("generate", generate)
    graph.add_node("validate", validate)
    graph.add_node("handoff", handoff)
    graph.add_edge(START, "route")
    graph.add_conditional_edges(
        "route", lambda state: "handoff" if "handoff_reason" in state else "load_context", ["handoff", "load_context"]
    )
    graph.add_conditional_edges("load_context", after_context, ["handoff", "order_tool", "generate"])
    graph.add_conditional_edges("order_tool", after_tool, ["handoff", "generate", END])
    graph.add_conditional_edges(
        "generate", lambda state: "handoff" if "handoff_reason" in state else "validate", ["handoff", "validate"]
    )
    graph.add_conditional_edges(
        "validate", lambda state: "handoff" if "handoff_reason" in state else END, ["handoff", END]
    )
    graph.add_edge("handoff", END)
    return graph.compile()
