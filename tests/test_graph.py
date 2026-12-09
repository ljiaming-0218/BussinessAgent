import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from agent.demo_knowledge import DEMO_KNOWLEDGE
from agent.graph import AgentLimits, AgentTurn, ModelResult, build_agent_graph
from agent.tools import OrderLookupResult, SupportEvidence


@pytest.fixture(autouse=True)
def disable_hosted_tracing(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


def _run(graph, text, **turn_fields):
    turn = AgentTurn(text=text, conversation_id=uuid4(), shop_id="demo-shop", **turn_fields)
    return asyncio.run(graph.ainvoke({"turn": turn}))


async def _unexpected_call(*args):
    pytest.fail("This branch should reach a decision without calling the model or order tool")


def test_graph_generates_grounded_product_reply():
    async def model(request):
        payload = json.loads(request.user_content)
        assert "客服全局规则" in request.system_prompt and "售前场景" in request.system_prompt
        assert request.max_output_tokens == 1000
        assert payload["scene"] == "pre_sale"
        evidence = payload["evidence"]
        assert [item["text"] for item in evidence] == ["大号 80 × 50 厘米"]
        return ModelResult(
            payload={"scene": "pre_sale", "action": "reply", "text": evidence[0]["text"],
                     "evidence_ids": [evidence[0]["evidence_id"]]},
            output_tokens=100,
        )

    graph = build_agent_graph(model, count_input_tokens=lambda _: 300, knowledge=DEMO_KNOWLEDGE)
    result = _run(graph, "大号多大", product_id="demo-b")
    assert result["decision"].action == "reply"
    assert result["decision"].evidence_ids == ["demo-shop:demo-b:large-size:v1"]
    assert result["decision"].evidence_ids == [item.evidence_id for item in result["evidence"]]


def test_empty_dynamic_knowledge_never_falls_back_to_demo():
    async def model(request):
        assert json.loads(request.user_content)["evidence"] == []
        return ModelResult({"scene": "pre_sale", "action": "clarify", "text": "请提供商品资料"}, 40)

    graph = build_agent_graph(
        model, count_input_tokens=lambda _: 100, knowledge=DEMO_KNOWLEDGE,
        load_knowledge=lambda *_: (None, ()),
    )
    result = _run(graph, "大号多大", product_id="demo-b")
    assert result["decision"].action == "clarify"
    assert result["evidence"] == ()


def test_graph_clarifies_which_order_using_only_authorized_candidates():
    async def lookup(scope, request):
        assert scope.shop_id == "demo-shop" and scope.customer_id == "customer-a"
        assert request.suffix is None
        return OrderLookupResult(
            evidence=(SupportEvidence(evidence_id="order-candidates", text="1234、5678", source="订单系统"),),
            candidate_suffixes=("1234", "5678"),
        )

    graph = build_agent_graph(_unexpected_call, count_input_tokens=lambda _: 300, lookup_order=lookup)
    result = _run(graph, "我的订单到哪了", verified_customer_id="customer-a")
    decision = result["decision"]
    assert decision.action == "clarify"
    assert decision.text == "请回复要查询的订单尾号：1234、5678。"
    assert decision.evidence_ids == ["order-candidates"]


def test_graph_checks_confirmed_order_suffix_with_trusted_identity():
    async def lookup(scope, request):
        assert scope.customer_id == "customer-a"
        assert request.suffix == "5678"
        return OrderLookupResult(
            evidence=(SupportEvidence(evidence_id="shipment-1", text="已签收", source="承运商"),)
        )

    async def model(request):
        evidence = json.loads(request.user_content)["evidence"]
        assert evidence == [{"evidence_id": "shipment-1", "text": "已签收", "source": "承运商"}]
        return ModelResult(
            payload='{"scene":"in_sale","action":"reply","text":"已签收。","evidence_ids":["shipment-1"]}',
            output_tokens=80,
        )

    graph = build_agent_graph(model, count_input_tokens=lambda _: 300, lookup_order=lookup)
    result = _run(graph, "5678", verified_customer_id="customer-a", awaiting_order_choice=True)
    assert result["decision"].action == "reply"
    assert result["decision"].text == "已签收。"


@pytest.mark.parametrize(
    ("message", "reason_fragment"),
    [("我要人工", "顾客要求人工处理"), ("查物流", "身份尚未验证")],
)
def test_graph_hands_off_before_using_unavailable_permissions(message, reason_fragment):
    graph = build_agent_graph(_unexpected_call, count_input_tokens=lambda _: 300, lookup_order=_unexpected_call)
    result = _run(graph, message)
    assert result["decision"].action == "handoff"
    assert reason_fragment in result["decision"].handoff_reason


@pytest.mark.parametrize(
    ("overrides", "reason_fragment"),
    [
        ({"evidence_ids": ["other-shop-evidence"]}, "本轮授权证据"),
        ({"evidence_ids": []}, "本轮授权证据"),
        ({"scene": "after_sale"}, "路由不一致"),
        ({"action": "lookup_order"}, "格式无效"),
    ],
)
def test_graph_rejects_invalid_model_decisions(overrides, reason_fragment):
    async def model(request):
        evidence = json.loads(request.user_content)["evidence"]
        return ModelResult(
            payload={"scene": "pre_sale", "action": "reply", "text": "大号 60 × 40 厘米",
                     "evidence_ids": [evidence[0]["evidence_id"]], **overrides},
            output_tokens=100,
        )

    graph = build_agent_graph(model, count_input_tokens=lambda _: 300, knowledge=DEMO_KNOWLEDGE)
    result = _run(graph, "大号多大", product_id="demo-a")
    assert result["decision"].action == "handoff"
    assert reason_fragment in result["decision"].handoff_reason


def test_graph_stops_before_model_when_turn_or_input_budget_is_exhausted():
    graph = build_agent_graph(_unexpected_call, count_input_tokens=lambda _: 8001)
    by_tokens = _run(graph, "大号多大")
    assert "模型额度" in by_tokens["decision"].handoff_reason

    expired_at = datetime.now(UTC) - timedelta(seconds=11)
    by_time = _run(graph, "大号多大", received_at=expired_at)
    assert "处理时限" in by_time["decision"].handoff_reason


@pytest.mark.parametrize(
    ("usage", "reason_fragment"),
    [({"output_tokens": 1001}, "模型输出超过"), ({"input_tokens": 8001, "output_tokens": 20}, "实际模型输入超过")],
)
def test_graph_rejects_decision_with_excess_reported_token_usage(usage, reason_fragment):
    async def model(request):
        return ModelResult(
            payload={"scene": "pre_sale", "action": "clarify", "text": "哪款商品？"},
            **usage,
        )

    graph = build_agent_graph(model, count_input_tokens=lambda _: 300)
    result = _run(graph, "大号多大")
    assert result["decision"].action == "handoff"
    assert reason_fragment in result["decision"].handoff_reason


def test_graph_ignores_model_result_returned_after_timeout():
    async def model(request):
        try:
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            return ModelResult(payload={"scene": "pre_sale", "action": "clarify", "text": "哪款商品？"}, output_tokens=20)

    graph = build_agent_graph(model, count_input_tokens=lambda _: 300, limits=AgentLimits(model_seconds=0.01))
    result = _run(graph, "大号多大")
    assert result["decision"].action == "handoff"
    assert "模型回复超时" in result["decision"].handoff_reason


def test_graph_hands_off_when_order_lookup_times_out():
    async def lookup(scope, request):
        await asyncio.sleep(1)
        return OrderLookupResult()

    graph = build_agent_graph(
        _unexpected_call, count_input_tokens=lambda _: 300, lookup_order=lookup, limits=AgentLimits(tool_seconds=0.01)
    )
    result = _run(graph, "查物流", verified_customer_id="customer-a")
    assert result["decision"].action == "handoff"
    assert "订单查询超时" in result["decision"].handoff_reason
