import json
from datetime import timedelta
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest

from fastapi.testclient import TestClient
from psycopg import connect

from agent.graph import ModelResult
from agent.model_client import OpenAICompatibleModel
from database.repository import (
    DEMO_MULTI_FIRST_ORDER_ID,
    DEMO_MULTI_SECOND_ORDER_ID,
    ConversationRepository,
    CustomerNoteSourceError,
)
from server.main import app

pytestmark = pytest.mark.usefixtures("configure_test_database")


def _wait_for_replies(client: TestClient, path: str, count: int) -> dict:
    deadline = monotonic() + 5
    while monotonic() < deadline:
        response = client.get(path)
        assert response.status_code == 200
        history = response.json()
        replies = [item for item in history["items"] if item["direction"] == "outbound"]
        if len(replies) >= count:
            return history
        sleep(0.05)
    pytest.fail(f"Timed out waiting for {count} reply(s) at {path}")


def test_healthz_returns_ok() -> None:
    with TestClient(app) as client:
        response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_demo_chat_page_renders() -> None:
    with TestClient(app) as client:
        response = client.get("/demo/chat")

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "/static/chat.js" in response.text


def test_stage0_auto_reply_delivery_and_isolation() -> None:
    with TestClient(app) as client:
        conv1_resp = client.post("/api/v1/demo/conversations")
        assert conv1_resp.status_code == 201
        conv1_id = conv1_resp.json()["conversation_id"]

        conv2_resp = client.post("/api/v1/demo/conversations")
        assert conv2_resp.status_code == 201
        conv2_id = conv2_resp.json()["conversation_id"]

        post_resp = client.post(
            f"/api/v1/conversations/{conv1_id}/messages",
            json={"client_message_id": "msg-001", "text": "大号多大"},
        )
        assert post_resp.status_code == 201
        inbound_id = post_resp.json()["message_id"]

        body = _wait_for_replies(client, f"/api/v1/conversations/{conv1_id}/messages", 1)
        assert body["conversation_id"] == conv1_id

        items = body["items"]
        assert len(items) == 2

        inbound_item, outbound_item = items
        assert inbound_item["message_id"] == inbound_id
        assert inbound_item["direction"] == "inbound"
        assert inbound_item["source"] == "customer"
        assert inbound_item["text"] == "大号多大"
        assert inbound_item["delivery_status"] is None

        assert outbound_item["message_id"] != inbound_id
        assert outbound_item["direction"] == "outbound"
        assert outbound_item["source"] == "assistant"
        assert outbound_item["text"] == "大号 60 × 40 厘米"
        assert outbound_item["delivery_status"] == "sent"
        assert outbound_item["channel_message_id"]

        # Duplicate client_message_id with same text reuses existing inbound record.
        dup_resp = client.post(
            f"/api/v1/conversations/{conv1_id}/messages",
            json={"client_message_id": "msg-001", "text": "大号多大"},
        )
        assert dup_resp.status_code == 201
        assert dup_resp.json()["message_id"] == inbound_id
        assert len(client.get(f"/api/v1/conversations/{conv1_id}/messages").json()["items"]) == 2

        # Duplicate client_message_id with different text returns 409 Conflict.
        conflict_resp = client.post(
            f"/api/v1/conversations/{conv1_id}/messages",
            json={"client_message_id": "msg-001", "text": "中号多大"},
        )
        assert conflict_resp.status_code == 409

        # Other conversation remains isolated.
        conv2_messages = client.get(f"/api/v1/conversations/{conv2_id}/messages")
        assert conv2_messages.status_code == 200
        assert conv2_messages.json()["items"] == []


@pytest.mark.parametrize(
    ("shop_id", "expected_status"),
    [("demo-shop", "运输中"), ("demo-shop-b", "已签收")],
)
def test_single_order_reply_uses_conversation_shop(shop_id: str, expected_status: str) -> None:
    with TestClient(app) as client:
        created = client.post("/api/v1/demo/conversations", json={"shop_id": shop_id})
        assert created.status_code == 201
        conversation_id = created.json()["conversation_id"]
        path = f"/api/v1/conversations/{conversation_id}/messages"

        response = client.post(path, json={"client_message_id": "order-1", "text": "查物流"})
        assert response.status_code == 201

        history = _wait_for_replies(client, path, 1)
        assert [item["text"] for item in history["items"]] == [
            "查物流",
            f"你的订单最新物流状态：{expected_status}。",
        ]


@pytest.mark.parametrize(
    ("shop_id", "local_suffix", "other_shop_suffix", "expected_status"),
    [("demo-shop", "5678", "9012", "运输中"), ("demo-shop-b", "9012", "5678", "已签收")],
)
def test_order_clarification_stays_in_conversation_shop(
    shop_id: str, local_suffix: str, other_shop_suffix: str, expected_status: str
) -> None:
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/demo/conversations", json={"shop_id": shop_id, "order_scenario": "multiple"}
        )
        assert created.status_code == 201
        conversation_id = created.json()["conversation_id"]
        path = f"/api/v1/conversations/{conversation_id}/messages"

        for index, text in enumerate(("查物流", f"尾号 {other_shop_suffix}", "尾号 1234"), start=1):
            response = client.post(path, json={"client_message_id": f"order-{index}", "text": text})
            assert response.status_code == 201

        history = _wait_for_replies(client, path, 3)
        replies = [item["text"] for item in history["items"] if item["direction"] == "outbound"]
        assert replies == [
            f"查到多笔订单，请回复你要查的订单尾号：1234、{local_suffix}。",
            f"这个尾号未能确定一笔订单。请从这些尾号中选择：1234、{local_suffix}。",
            f"尾号 1234 的订单最新物流状态：{expected_status}。",
        ]


def test_invalid_inputs_and_missing_conversation() -> None:
    with TestClient(app) as client:
        invalid_shop = client.post("/api/v1/demo/conversations", json={"shop_id": "unknown-shop"})
        assert invalid_shop.status_code == 422

        conv_id = client.post("/api/v1/demo/conversations").json()["conversation_id"]

        blank_resp = client.post(
            f"/api/v1/conversations/{conv_id}/messages",
            json={"client_message_id": "msg-blank", "text": "   "},
        )
        assert blank_resp.status_code == 422

        missing_id = uuid4()
        not_found_post = client.post(
            f"/api/v1/conversations/{missing_id}/messages",
            json={"client_message_id": "msg-404", "text": "大号多大"},
        )
        assert not_found_post.status_code == 404

        not_found_get = client.get(f"/api/v1/conversations/{missing_id}/messages")
        assert not_found_get.status_code == 404


def _enable_agent_with_fake_model(monkeypatch, generate) -> None:
    class FakeModel:
        def count_input_tokens(self, request):
            return 300

        async def generate(self, request):
            return generate(json.loads(request.user_content))

        async def aclose(self):
            pass

    monkeypatch.setenv("BUSSINESS_AGENT_ENABLE_MODEL", "true")
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    monkeypatch.setattr(OpenAICompatibleModel, "from_env", lambda *, limits: FakeModel())


def _model_reply(payload, text: str) -> ModelResult:
    return ModelResult(
        payload={"scene": payload["scene"], "action": "reply", "text": text,
                 "evidence_ids": [item["evidence_id"] for item in payload["evidence"]]},
        output_tokens=100,
    )


@pytest.mark.parametrize("model_enabled", [False, True])
def test_confirmed_product_memory_is_scoped_current_and_expiring(monkeypatch, test_database_url, model_enabled):
    model_messages = []

    def generate(payload):
        model_messages.append(payload["customer_message"])
        if payload["evidence"]:
            return _model_reply(payload, payload["evidence"][0]["text"])
        return ModelResult(
            payload={"scene": payload["scene"], "action": "handoff", "handoff_reason": "本轮无须自动回答"},
            output_tokens=50,
        )

    if model_enabled:
        _enable_agent_with_fake_model(monkeypatch, generate)

    def create_chat(client, **payload):
        response = client.post("/api/v1/demo/conversations", json=payload)
        assert response.status_code == 201
        return UUID(response.json()["conversation_id"])

    def post_message(client, conversation_id, text):
        response = client.post(
            f"/api/v1/conversations/{conversation_id}/messages",
            json={"client_message_id": str(uuid4()), "text": text},
        )
        assert response.status_code == 201
        return UUID(response.json()["message_id"])

    previous_question = "上次那个商品的大号尺寸是多少？"
    clarify = "请问你说的上次那款商品是哪一款？"
    with TestClient(app) as client:
        repository = ConversationRepository(test_database_url)
        original = create_chat(client)
        second_shop = create_chat(client, shop_id="demo-shop-b")
        source_id = post_message(client, original, "我确认上次问的是商品 B")
        with pytest.raises(CustomerNoteSourceError):
            repository.confirm_customer_product(second_shop, source_id, "demo-b", "tester", validity=timedelta(days=30))
        first = repository.confirm_customer_product(original, source_id, "demo-b", "tester", validity=timedelta(days=30))
        assert repository.confirm_customer_product(
            original, source_id, "demo-b", "tester", validity=timedelta(days=30)
        ) == first

        same_customer = create_chat(client)
        another_customer = create_chat(client, order_scenario="multiple")
        explicit_product = create_chat(client, product_id="demo-a")
        for conversation_id, expected in [
            (same_customer, "大号 80 × 50 厘米"),
            (second_shop, clarify),
            (another_customer, clarify),
            (explicit_product, "大号 60 × 40 厘米"),
        ]:
            post_message(client, conversation_id, previous_question)
            messages = _wait_for_replies(client, f"/api/v1/conversations/{conversation_id}/messages", 1)["items"]
            assert messages[-1]["text"] == expected

        post_message(client, same_customer, "大号多大")
        path = f"/api/v1/conversations/{same_customer}/messages"
        assert _wait_for_replies(client, path, 2)["items"][-1]["text"] == "大号 60 × 40 厘米"

        correction_id = post_message(client, original, "更正一下，上次问的是商品 A")
        latest = repository.confirm_customer_product(
            original, correction_id, "demo-a", "tester", validity=timedelta(days=30)
        )
        assert latest.supersedes_note_id == first.note_id
        post_message(client, same_customer, previous_question)
        assert _wait_for_replies(client, path, 3)["items"][-1]["text"] == "大号 60 × 40 厘米"

        with connect(test_database_url) as connection:
            connection.execute(
                """UPDATE customer_product_notes SET confirmed_at = clock_timestamp() - INTERVAL '2 days',
                       expires_at = clock_timestamp() - INTERVAL '1 day' WHERE note_id = %s""",
                (latest.note_id,),
            )
        post_message(client, same_customer, previous_question)
        assert _wait_for_replies(client, path, 4)["items"][-1]["text"] == clarify

    assert previous_question not in model_messages


@pytest.mark.parametrize("model_enabled", [False, True])
def test_product_switch_applies_to_follow_up_in_the_same_conversation(monkeypatch, model_enabled):
    calls = []

    def generate(payload):
        calls.append(payload)
        return _model_reply(payload, payload["evidence"][0]["text"])

    if model_enabled:
        _enable_agent_with_fake_model(monkeypatch, generate)

    with TestClient(app) as client:
        first = client.post("/api/v1/demo/conversations")
        other = client.post("/api/v1/demo/conversations")
        assert first.status_code == other.status_code == 201
        first_path = f"/api/v1/conversations/{first.json()['conversation_id']}/messages"
        other_path = f"/api/v1/conversations/{other.json()['conversation_id']}/messages"
        before = {"client_message_id": "size-before-switch", "text": "大号多大"}
        switch = {"client_message_id": "switch-to-b", "text": "切换到商品 B"}
        follow_up = {"client_message_id": "size-after-switch", "text": "那大号呢？"}

        assert client.post(first_path, json=before).status_code == 201
        accepted = client.post(first_path, json=switch)
        retried = client.post(first_path, json=switch)
        assert accepted.status_code == retried.status_code == 201
        assert accepted.json() == retried.json()
        assert client.post(first_path, json=follow_up).status_code == 201

        messages = _wait_for_replies(client, first_path, 3)["items"]
        assert [message["text"] for message in messages if message["direction"] == "outbound"] == [
            "大号 60 × 40 厘米", "已切换到商品 B。", "大号 80 × 50 厘米",
        ]
        assert [message["text"] for message in messages if message["direction"] == "inbound"] == [
            before["text"], switch["text"], follow_up["text"],
        ]
        assert client.post(other_path, json=follow_up).status_code == 201
        other_messages = _wait_for_replies(client, other_path, 1)["items"]
        assert other_messages[-1]["text"] == "大号 60 × 40 厘米"

    if model_enabled:
        assert [call["customer_message"] for call in calls] == [before["text"], follow_up["text"], follow_up["text"]]
        assert [call["evidence"][0]["evidence_id"] for call in calls] == [
            "demo-shop:demo-a:large-size:v1", "demo-shop:demo-b:large-size:v1", "demo-shop:demo-a:large-size:v1",
        ]


def test_model_decision_uses_verified_fact_and_one_delivery_per_inbound(monkeypatch, test_database_url):
    calls = []

    def generate(payload):
        calls.append(payload)
        return _model_reply(payload, "大号是 100 × 90 厘米，明天必达。")

    _enable_agent_with_fake_model(monkeypatch, generate)
    with TestClient(app) as client:
        created = client.post("/api/v1/demo/conversations", json={"product_id": "demo-b"})
        assert created.status_code == 201
        path = f"/api/v1/conversations/{created.json()['conversation_id']}/messages"
        payload = {"client_message_id": "agent-size", "text": "想了解大号的长宽尺寸"}
        first = client.post(path, json=payload)
        duplicate = client.post(path, json=payload)
        assert first.status_code == duplicate.status_code == 201
        assert first.json() == duplicate.json()
        history = _wait_for_replies(client, path, 1)["items"]
        assert [item["text"] for item in history] == [payload["text"], "大号 80 × 50 厘米"]
        assert history[-1]["delivery_status"] == "sent"
        assert len(calls) == 1

        with connect(test_database_url) as connection:
            rows = connection.execute(
                """SELECT turn.status, turn.draft_text, delivery.text, delivery.status
                   FROM agent_turns turn JOIN delivery_tasks delivery USING (trigger_message_id)
                   WHERE turn.trigger_message_id = %s""",
                (UUID(first.json()["message_id"]),),
            ).fetchall()
        assert rows == [("reply", "大号是 100 × 90 厘米，明天必达。", "大号 80 × 50 厘米", "sent")]


@pytest.mark.parametrize("model_enabled", [False, True])
def test_current_order_updates_and_uses_fresh_authorized_logistics(monkeypatch, test_database_url, model_enabled):
    if model_enabled:
        _enable_agent_with_fake_model(monkeypatch, lambda payload: _model_reply(payload, payload["evidence"][0]["text"]))

    with TestClient(app) as client:
        created = client.post("/api/v1/demo/conversations", json={"order_scenario": "multiple"})
        assert created.status_code == 201
        conversation_id = created.json()["conversation_id"]
        path = f"/api/v1/conversations/{conversation_id}/messages"

        assert client.post(path, json={"client_message_id": "list-orders", "text": "我的订单到哪了？"}).status_code == 201
        assert client.post(path, json={"client_message_id": "choose-order", "text": "1234"}).status_code == 201
        assert _wait_for_replies(client, path, 2)["items"][-1]["text"] == "尾号 1234 的订单最新物流状态：运输中。"

        with connect(test_database_url) as connection:
            connection.execute(
                """INSERT INTO shipment_events (event_id, order_id, status, occurred_at)
                   VALUES ('later-scan', %s, '派送中', '2099-01-01T00:00:00Z')""",
                (DEMO_MULTI_FIRST_ORDER_ID,),
            )
        assert client.post(path, json={"client_message_id": "check-current", "text": "那单签收了吗？"}).status_code == 201
        assert _wait_for_replies(client, path, 3)["items"][-1]["text"] == "尾号 1234 的订单最新物流状态：派送中。"

        assert client.post(path, json={"client_message_id": "change-order", "text": "查尾号 5678 的订单"}).status_code == 201
        assert client.post(path, json={"client_message_id": "check-again", "text": "那单呢？"}).status_code == 201
        history = _wait_for_replies(client, path, 5)["items"]
        assert [item["text"] for item in history if item["direction"] == "outbound"][-2:] == [
            "尾号 5678 的订单最新物流状态：已签收。",
            "尾号 5678 的订单最新物流状态：已签收。",
        ]

        with connect(test_database_url) as connection:
            connection.execute("UPDATE orders SET shop_id = 'demo-shop-b' WHERE order_id = %s", (DEMO_MULTI_SECOND_ORDER_ID,))
        assert client.post(path, json={"client_message_id": "check-revoked", "text": "那单呢？"}).status_code == 201
        assert _wait_for_replies(client, path, 6)["items"][-1]["text"] == "请确认要查询的订单尾号：1234。"


def test_agent_order_clarification_keeps_the_second_shops_candidates(monkeypatch):
    _enable_agent_with_fake_model(monkeypatch, lambda payload: _model_reply(payload, payload["evidence"][0]["text"]))
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/demo/conversations", json={"shop_id": "demo-shop-b", "order_scenario": "multiple"}
        )
        assert created.status_code == 201
        path = f"/api/v1/conversations/{created.json()['conversation_id']}/messages"
        for index, text in enumerate(("我想查订单进度", "尾号 5678", "尾号 1234"), start=1):
            response = client.post(path, json={"client_message_id": f"agent-order-{index}", "text": text})
            assert response.status_code == 201
        history = _wait_for_replies(client, path, 3)["items"]
        assert [item["text"] for item in history if item["direction"] == "outbound"] == [
            "查到多笔订单，请回复你要查的订单尾号：1234、9012。",
            "这个尾号未能确定一笔订单。请从这些尾号中选择：1234、9012。",
            "尾号 1234 的订单最新物流状态：已签收。",
        ]


def test_agent_turn_hands_off_if_catalog_fact_changes_before_enqueue(monkeypatch, test_database_url):
    def generate(payload):
        with connect(test_database_url) as connection:
            connection.execute("UPDATE products SET large_length_cm = 85 WHERE product_id = 'demo-b'")
        return _model_reply(payload, payload["evidence"][0]["text"])

    _enable_agent_with_fake_model(monkeypatch, generate)
    with TestClient(app) as client:
        created = client.post("/api/v1/demo/conversations", json={"product_id": "demo-b"})
        assert created.status_code == 201
        path = f"/api/v1/conversations/{created.json()['conversation_id']}/messages"
        response = client.post(path, json={"client_message_id": "stale", "text": "大号多大"})
        assert response.status_code == 201
        message_id = UUID(response.json()["message_id"])
        deadline = monotonic() + 5
        with connect(test_database_url, autocommit=True) as connection:
            while monotonic() < deadline:
                row = connection.execute(
                    "SELECT status, handoff_reason FROM agent_turns WHERE trigger_message_id = %s", (message_id,)
                ).fetchone()
                if row == ("handoff", "引用的业务事实已变化或无法核实"):
                    break
                sleep(0.05)
            else:
                pytest.fail("Agent turn did not record the handoff for stale evidence")
            assert connection.execute(
                "SELECT 1 FROM delivery_tasks WHERE trigger_message_id = %s", (message_id,)
            ).fetchone() is None
        assert [item["direction"] for item in client.get(path).json()["items"]] == ["inbound"]
