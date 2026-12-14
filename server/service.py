import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
from os import getenv
from uuid import UUID, uuid4

from fastapi.concurrency import run_in_threadpool

from agent.buyer_vision import analyze_buyer_images
from agent.demo_knowledge import DEMO_KNOWLEDGE
from agent.graph import RETURN_POLICY_TERMS, AgentLimits, AgentTurn, build_agent_graph
from agent.l1_triage import check_outbound_safety, extract_buyer_slots, triage_inbound_message
from agent.model_client import OpenAICompatibleModel
from agent.tools import OrderLookupRequest, OrderLookupResult, OrderLookupScope, SupportEvidence
from database.repository import (
    DEMO_SHOP_ID,
    AgentResolution,
    ConversationReception,
    ConversationRepository,
    DuplicateMessageConflictError,
    MessageRecord,
    OrderLookup,
    PreviousProductLookup,
    ProductSpec,
    ReplyData,
    ReplyIntent,
    ShopPolicyLookup,
    WidgetSession,
)
from memory.context import asks_previous_product_size, parse_order_lookup, parse_product_selection
from schemas.agent_decision import AgentDecision
from schemas.copilot import ItemCardPayload

from .channels import LocalChannelAdapter


logger = logging.getLogger(__name__)


class ConversationService:
    """Persist customer messages and process rule or Agent decisions for local delivery."""

    def __init__(
        self,
        repository: ConversationRepository,
        channel: LocalChannelAdapter | None = None,
        model: OpenAICompatibleModel | None = None,
        *,
        vision_model: OpenAICompatibleModel | None = None,
        debounce_seconds: float | None = None,
        agent_limits: AgentLimits = AgentLimits(),
    ) -> None:
        self._repository = repository
        self._channel = channel or LocalChannelAdapter()
        self._vision_model = vision_model
        if debounce_seconds is None:
            raw_debounce = getenv("BUSSINESS_AGENT_DEBOUNCE_SECONDS", "0").strip()
            try:
                self._debounce_seconds = max(0.0, float(raw_debounce))
            except ValueError:
                self._debounce_seconds = 0.0
        else:
            self._debounce_seconds = max(0.0, float(debounce_seconds))
        self._agent_limits = agent_limits
        self._agent_graph = None
        if model is not None:
            self._agent_graph = build_agent_graph(
                model.generate,
                count_input_tokens=model.count_input_tokens,
                knowledge=(entry for entry in DEMO_KNOWLEDGE if entry.scene != "after_sale"),
                load_knowledge=self._load_turn_knowledge,
                lookup_order=self._lookup_order_evidence,
                limits=self._agent_limits,
            )

    def create_conversation(
        self,
        product_id: str | None = None,
        *,
        multiple_orders: bool = False,
        shop_id: str = DEMO_SHOP_ID,
        widget_session: WidgetSession | None = None,
    ) -> UUID:
        """Create a new demo conversation and return its identifier."""
        conversation_id = uuid4()
        self._repository.create_conversation(
            conversation_id, product_id, multiple_orders=multiple_orders, shop_id=shop_id, widget_session=widget_session
        )
        return conversation_id

    def take_over_conversation(self, conversation_id: UUID, shop_id: str, agent_id: str) -> ConversationReception:
        return self._repository.take_over_conversation(conversation_id, shop_id, agent_id)

    def send_human_message(
        self,
        conversation_id: UUID,
        shop_id: str,
        agent_id: str,
        reception_version: int,
        client_message_id: str,
        text: str,
    ) -> UUID:
        return self._repository.enqueue_human_message(
            conversation_id, shop_id, agent_id, reception_version, client_message_id, text
        )

    def resume_auto(
        self, conversation_id: UUID, shop_id: str, agent_id: str, reception_version: int
    ) -> ConversationReception:
        return self._repository.resume_auto(conversation_id, shop_id, agent_id, reception_version)

    def record_inbound_message(
        self,
        conversation_id: UUID,
        client_message_id: str,
        text: str,
        *,
        item_card: ItemCardPayload | None = None,
        image_urls: Sequence[str] = (),
        widget_token_hash: bytes | None = None,
    ) -> UUID:
        """Record a customer message and answer supported business questions."""
        inbound = MessageRecord(
            message_id=uuid4(),
            direction="inbound",
            source="customer",
            text=text,
            created_at=datetime.now(UTC),
            client_message_id=client_message_id,
        )
        order_request = parse_order_lookup(text, allow_bare_suffix=True)
        intent = self._get_reply_intent(text)
        if intent is None and (order_request.suffix or order_request.use_current_order):
            intent = "order"
        return self._repository.record_inbound(
            conversation_id,
            inbound,
            intent,
            self._build_reply_text,
            order_request=order_request,
            agent_turn_seconds=self._agent_limits.turn_seconds if self._agent_graph is not None else None,
            debounce_seconds=self._debounce_seconds if self._agent_graph is not None else 0.0,
            product_selection=parse_product_selection(text) if self._agent_graph is None else None,
            item_card=item_card,
            image_urls=image_urls,
            widget_token_hash=widget_token_hash,
        )

    async def process_next_agent_turn(self, *, expire_stale: bool = True) -> bool:
        if self._agent_graph is None:
            return False
        task = await run_in_threadpool(partial(self._repository.claim_next_agent_turn, expire_stale=expire_stale))
        if task is None:
            return False

        try:
            selection = parse_product_selection(task.text)
            if selection is not None:
                await run_in_threadpool(
                    self._repository.finish_agent_turn, task, None, None,
                    lambda _: AgentResolution("reply", product_selection=selection),
                )
                return True

            if asks_previous_product_size(task.text):
                await run_in_threadpool(
                    self._repository.finish_agent_turn, task, "previous_product", None, self._resolve_previous_product,
                )
                return True

            scope = task.scope
            order_request = parse_order_lookup(task.text, allow_bare_suffix=scope.awaiting_order_choice)
            image_analysis = (
                await analyze_buyer_images(self._vision_model, task.image_urls, buyer_text=task.text)
                if task.image_urls else None
            )
            image_summary = image_analysis.summary if image_analysis else None
            catalog_knowledge = await run_in_threadpool(
                self._repository.load_catalog_knowledge, task.conversation_id, scope.shop_id, task.text,
            )
            context_products = await run_in_threadpool(
                self._repository.get_context_catalog_products, task.conversation_id, scope.shop_id,
            )
            triage = triage_inbound_message(task.text, products=context_products, image_summary=image_summary)
            if triage is not None and triage.requires_handoff:
                await run_in_threadpool(
                    self._repository.finish_agent_turn,
                    task,
                    None,
                    None,
                    lambda _: AgentResolution(
                        "handoff",
                        draft_text=triage.draft_text,
                        handoff_reason=triage.handoff_reason,
                        triage_tag=triage.triage_tag,
                        priority=triage.priority,
                        summary=triage.summary,
                        image_summary=triage.image_summary,
                        mark_waiting_human=triage.triage_tag in ("emotion_escalation", "after_sale_damage"),
                    ),
                )
                return True
            if triage is not None and not triage.requires_handoff and triage.draft_text:
                await run_in_threadpool(
                    self._repository.finish_agent_turn,
                    task,
                    None,
                    None,
                    lambda _: AgentResolution(
                        "reply",
                        delivery_text=triage.draft_text,
                        draft_text=triage.draft_text,
                        evidence_ids=triage.evidence_ids,
                        triage_tag=triage.triage_tag,
                        priority=triage.priority,
                        summary=triage.summary,
                    ),
                )
                return True
            has_single_catalog_product = bool(catalog_knowledge and catalog_knowledge[0] and catalog_knowledge[1])
            if (
                not has_single_catalog_product
                and self._get_reply_intent(task.text) not in ("order", "return_policy")
                and not order_request.suffix and not order_request.use_current_order
                and await run_in_threadpool(self._repository.finish_agent_turn, task)
            ):
                return True
            return_policy = None
            if any(term in task.text for term in RETURN_POLICY_TERMS):
                policy = await run_in_threadpool(self._repository.get_return_policy, task.conversation_id)
                if policy.text and policy.evidence_id:
                    return_policy = SupportEvidence(
                        evidence_id=policy.evidence_id, text=policy.text, source="店铺当前退货政策"
                    )
            recent_history = await run_in_threadpool(self._repository.list_recent_history, task.conversation_id, limit=10)
            buyer_slots = extract_buyer_slots(task.text)
            if image_analysis and image_analysis.measured_cm:
                buyer_slots["image_measured_cm"] = image_analysis.measured_cm
            turn = AgentTurn(
                text=task.text,
                conversation_id=task.conversation_id,
                shop_id=scope.shop_id,
                product_id=scope.product_id,
                verified_customer_id=scope.customer_id if scope.can_lookup_orders else None,
                awaiting_order_choice=scope.awaiting_order_choice,
                return_policy=return_policy,
                recent_history=recent_history,
                buyer_slots=buyer_slots,
                buyer_image_summary=image_summary,
                received_at=task.received_at,
                deadline=task.deadline,
            )
            result = await self._agent_graph.ainvoke({"turn": turn})
            decision = result["decision"]
            intent: ReplyIntent | None = None
            if decision.action == "reply" or (decision.action == "clarify" and decision.scene == "in_sale"):
                intent = {"pre_sale": "product", "in_sale": "order", "after_sale": "return_policy"}[decision.scene]
            await run_in_threadpool(
                self._repository.finish_agent_turn, task, intent, order_request,
                partial(
                    self._resolve_agent_delivery,
                    task.conversation_id,
                    decision,
                    result.get("evidence", ()),
                    image_summary=image_summary,
                ),
            )
        except Exception as error:
            logger.warning("Agent turn %s needs handoff: %s", task.task_id, type(error).__name__)
            await run_in_threadpool(
                self._repository.finish_agent_turn, task, None, None,
                lambda _: AgentResolution("handoff", handoff_reason="自动处理失败，请人工核实本轮咨询"),
            )
        return True

    def _resolve_previous_product(self, current: ReplyData | None) -> AgentResolution:
        if not isinstance(current, PreviousProductLookup):
            raise TypeError("Expected the previous product lookup")
        return AgentResolution(
            "reply" if current.spec is not None else "clarify",
            delivery_text=self._build_reply_text(current),
            evidence_ids=(f"customer-note:{current.note_id}",) if current.note_id is not None else (),
        )

    def _load_turn_knowledge(self, turn: AgentTurn, scene: str):
        if scene != "pre_sale":
            return None
        return self._repository.load_catalog_knowledge(turn.conversation_id, turn.shop_id, turn.text)

    async def _lookup_order_evidence(self, scope: OrderLookupScope, request: OrderLookupRequest) -> OrderLookupResult:
        result = await run_in_threadpool(
            self._repository.preview_order, scope.conversation_id, scope.shop_id, scope.customer_id, request
        )
        if result is None:
            return OrderLookupResult()
        return OrderLookupResult(
            evidence=(self._order_evidence(scope.conversation_id, result),),
            candidate_suffixes=result.candidate_suffixes,
        )

    def _order_evidence(self, conversation_id: UUID, result: OrderLookup) -> SupportEvidence:
        digest = sha256(f"{conversation_id}:{result!r}".encode("utf-8")).hexdigest()[:24]
        return SupportEvidence(
            evidence_id=f"order:{digest}", text=self._format_order_reply(result), source="当前会话的订单和物流记录"
        )

    def _resolve_agent_delivery(
        self,
        conversation_id: UUID,
        decision: AgentDecision,
        evidence: tuple[SupportEvidence, ...],
        current: ReplyData | None,
        *,
        image_summary: str | None = None,
    ) -> AgentResolution:
        if decision.action == "handoff":
            safety_blocked = bool(decision.handoff_reason and "红线" in decision.handoff_reason)
            return AgentResolution(
                "handoff",
                handoff_reason=decision.handoff_reason,
                triage_tag="safety_blocked" if safety_blocked else "knowledge_gap",
                priority="high" if safety_blocked else "normal",
                image_summary=image_summary,
                safety_blocked=safety_blocked,
            )

        cited = tuple(fact for fact in evidence if fact.evidence_id in decision.evidence_ids)
        if set(decision.evidence_ids) != {fact.evidence_id for fact in cited}:
            return AgentResolution("handoff", draft_text=decision.text, handoff_reason="本轮证据归属无法核实", triage_tag="knowledge_gap")
        if decision.action == "clarify" and decision.scene != "in_sale":
            question = (
                "你想了解哪款商品的哪项信息？" if decision.scene == "pre_sale"
                else "你想了解怎么申请售后，还是查询已有申请的进度？"
            )
            return AgentResolution("clarify", delivery_text=question, draft_text=decision.text, image_summary=image_summary)

        matched = None
        if isinstance(current, OrderLookup):
            fact = self._order_evidence(conversation_id, current)
            if fact in cited and bool(current.candidate_suffixes) == (decision.action == "clarify"):
                matched = fact
        elif decision.scene == "pre_sale" and cited and all(fact.evidence_id.startswith("catalog:") for fact in cited):
            delivery_text = cited[0].text if len(cited) == 1 else "\n".join(fact.text for fact in cited)
            safety = check_outbound_safety(delivery_text)
            if safety.blocked:
                return AgentResolution(
                    "handoff",
                    draft_text=decision.text,
                    handoff_reason=safety.reason,
                    triage_tag="safety_blocked",
                    priority="high",
                    safety_blocked=True,
                )
            return AgentResolution(
                decision.action,
                delivery_text=delivery_text,
                draft_text=decision.text,
                evidence_ids=tuple(fact.evidence_id for fact in cited),
                image_summary=image_summary,
            )
        elif isinstance(current, ProductSpec):
            current_text = self._build_reply_text(current)
            matched = next((fact for fact in cited if fact.text == current_text), None)
        elif isinstance(current, ShopPolicyLookup) and current.evidence_id is not None:
            matched = next((fact for fact in cited if (fact.evidence_id, fact.text) ==
                            (current.evidence_id, current.text)), None)

        if matched is None:
            return AgentResolution("handoff", draft_text=decision.text, handoff_reason="引用的业务事实已变化或无法核实", triage_tag="knowledge_gap")
        safety = check_outbound_safety(matched.text)
        if safety.blocked:
            return AgentResolution(
                "handoff",
                draft_text=decision.text,
                handoff_reason=safety.reason,
                triage_tag="safety_blocked",
                priority="high",
                safety_blocked=True,
            )
        return AgentResolution(
            decision.action,
            delivery_text=matched.text,
            draft_text=decision.text,
            evidence_ids=(matched.evidence_id,),
            image_summary=image_summary,
        )

    def dispatch_next_delivery(self, *, expire_stale: bool = True) -> bool:
        """Process one queued reply through its bound channel and persist the outcome."""
        task = self._repository.claim_next_delivery(expire_stale=expire_stale)
        if task is None:
            return False

        try:
            receipt = self._channel.prepare_delivery(task.text)
        except TimeoutError:
            self._repository.finish_delivery(task.task_id, "unknown", error="dispatch_timeout")
        except Exception:
            self._repository.finish_delivery(task.task_id, "unknown", error="channel_error")
        else:
            self._repository.finish_delivery(
                task.task_id,
                receipt.delivery_status,
                channel_message_id=receipt.channel_message_id,
                error=receipt.error,
            )
        return True

    @staticmethod
    def _get_reply_intent(text: str) -> ReplyIntent | None:
        if any(phrase in text for phrase in ("订单到哪了", "查物流", "物流到哪了", "订单进度")):
            return "order"
        if asks_previous_product_size(text):
            return "previous_product"
        size_follow_up = text.rstrip("？?。！!") in ("大号呢", "那大号呢")
        if size_follow_up or "大号多大" in text or "大号有多大" in text:
            return "product"
        if any(phrase in text for phrase in ("退货政策", "怎么退货", "如何退货", "退货流程")):
            return "return_policy"
        return None

    def _build_reply_text(self, result: ReplyData) -> str:
        if isinstance(result, PreviousProductLookup):
            if result.spec is None:
                return "请问你说的上次那款商品是哪一款？"
            result = result.spec
        if isinstance(result, ProductSpec):
            return f"大号 {result.large_length_cm} × {result.large_width_cm} 厘米"
        if isinstance(result, OrderLookup):
            return self._format_order_reply(result)
        return result.text or "当前会话没有查到店铺退货政策，请在订单售后页面查看。"

    @staticmethod
    def _format_order_reply(result: OrderLookup) -> str:
        if result.order_count == 0:
            return "当前会话查不到可查询的订单。"
        if result.candidate_suffixes:
            choices = "、".join(result.candidate_suffixes)
            if result.selection_failed:
                return f"这个尾号未能确定一笔订单。请从这些尾号中选择：{choices}。"
            if result.order_count == 1:
                return f"请确认要查询的订单尾号：{choices}。"
            return f"查到多笔订单，请回复你要查的订单尾号：{choices}。"
        order = f"尾号 {result.selected_suffix} 的订单" if result.selected_suffix else "你的订单"
        if result.latest_status is None:
            return f"查到了{order}，目前还没有物流记录。"
        return f"{order}最新物流状态：{result.latest_status}。"

    def list_messages(self, conversation_id: UUID, *, widget_token_hash: bytes | None = None) -> list[MessageRecord]:
        """Return messages for a conversation in chronological order."""
        return self._repository.list_messages(conversation_id, widget_token_hash=widget_token_hash)
