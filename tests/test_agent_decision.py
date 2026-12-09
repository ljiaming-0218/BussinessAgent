import pytest
from pydantic import ValidationError

from schemas.agent_decision import AgentDecision


@pytest.mark.parametrize(
    "payload",
    [
        {"scene": "pre_sale", "action": "reply", "text": "大号 60 × 40 厘米", "evidence_ids": ["spec-1"]},
        {"scene": "in_sale", "action": "clarify", "text": "请问要查哪笔订单？"},
        {"scene": "after_sale", "action": "handoff", "handoff_reason": "顾客要求退款"},
    ],
)
def test_agent_decision_accepts_supported_actions(payload):
    decision = AgentDecision.model_validate(payload)
    assert decision.model_dump(exclude_none=True) == {"evidence_ids": [], **payload}


@pytest.mark.parametrize(
    "overrides",
    [
        {"text": None},
        {"action": "clarify", "text": "  "},
        {"action": "handoff", "text": None, "handoff_reason": "  "},
        {"action": "handoff", "handoff_reason": "请求退款"},
        {"handoff_reason": "内部交接原因"},
        {"evidence_ids": ["spec-1", "  "]},
        {"scene": "other"},
        {"action": "send"},
        {"shop_id": "demo-shop-b"},
    ],
)
def test_agent_decision_rejects_invalid_output(overrides):
    payload = {"scene": "pre_sale", "action": "reply", "text": "可以。", **overrides}
    with pytest.raises(ValidationError):
        AgentDecision.model_validate(payload)
