import asyncio
import json

from fastapi.testclient import TestClient
from psycopg import connect

from agent.graph import AgentLimits, ModelResult
from database.repository import ConversationRepository
from server.main import app
from server.service import ConversationService


def test_desk_reads_and_settings_are_scoped_to_staff_shop(configure_test_database, monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "staff-test-token")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_ID", "staff-test")
    headers = {"Authorization": "Bearer staff-test-token"}

    with TestClient(app) as client:
        page = client.get("/desk")
        assert page.status_code == 200 and 'id="staff-token"' in page.text
        assert "staff-test-token" not in page.text
        assert client.get("/api/v1/desk/settings").status_code == 401
        assert client.get("/api/v1/desk/conversations").status_code == 401

        home = client.post("/api/v1/demo/conversations").json()["conversation_id"]
        other = client.post("/api/v1/demo/conversations", json={"shop_id": "demo-shop-b"}).json()["conversation_id"]
        conversations = client.get("/api/v1/desk/conversations", headers=headers)
        assert conversations.headers["Cache-Control"] == "no-store"
        assert [item["conversation_id"] for item in conversations.json()["items"]] == [home]
        assert client.get(f"/api/v1/desk/conversations/{other}", headers=headers).status_code == 404
        assert client.patch("/api/v1/shops/demo-shop-b/auto-reply", headers=headers, json={"enabled": False}).status_code == 404
        assert client.post("/api/v1/knowledge", headers=headers, json={
            "text": "另一家店的政策", "expected_version": 0, "shop_id": "demo-shop-b",
        }).status_code == 422

        text = "测试版本二，请在订单详情页申请。"
        saved = client.post("/api/v1/knowledge", headers=headers, json={"text": text, "expected_version": 1})
        assert saved.json() == {"text": text, "version": 2}
        assert client.post("/api/v1/knowledge", headers=headers, json={
            "text": "基于旧版的修改", "expected_version": 1,
        }).status_code == 409
        assert client.get("/api/v1/desk/settings", headers=headers).json()["return_policy"] == text


def test_disabling_shop_auto_reply_cancels_only_its_pending_auto_replies(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    service = ConversationService(repository)
    home = service.create_conversation()
    other = service.create_conversation(shop_id="demo-shop-b")
    service.record_inbound_message(home, "first", "大号多大")
    in_flight = repository.claim_next_delivery()
    assert in_flight is not None
    service.record_inbound_message(home, "second", "大号多大")
    service.record_inbound_message(other, "first", "大号多大")

    repository.set_shop_auto_reply("demo-shop", False)
    repository.finish_delivery(in_flight.task_id, "sent", channel_message_id="local-in-flight")
    service.record_inbound_message(home, "third", "大号多大")
    detail = repository.read_desk_conversation(home, "demo-shop")
    assert [(row["status"], row["last_error"]) for row in detail["deliveries"]] == [
        ("canceled", "shop_auto_reply_disabled"), ("sent", None),
    ]
    assert [message["source"] for message in detail["messages"]].count("customer") == 3
    other_task = repository.claim_next_delivery()
    assert other_task is not None and other_task.conversation_id == other

    reception = service.take_over_conversation(home, "demo-shop", "staff-test")
    service.send_human_message(home, "demo-shop", "staff-test", reception.reception_version, "manual", "我来处理。")
    assert service.dispatch_next_delivery()
    assert repository.read_desk_conversation(home, "demo-shop")["messages"][-1]["source"] == "human"
    service.resume_auto(home, "demo-shop", "staff-test", reception.reception_version)
    repository.set_shop_auto_reply("demo-shop", True)
    service.record_inbound_message(home, "fourth", "大号多大")
    assert service.dispatch_next_delivery()


def test_return_policy_version_is_preserved_and_used_by_new_rule_reply(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    service = ConversationService(repository)
    home = service.create_conversation()
    original = repository.get_return_policy(home)
    text = "请在订单详情中提交退货申请，确认后按页面地址寄回。"
    assert repository.save_return_policy("demo-shop", "staff-test", text, 1) == 2
    assert repository.save_return_policy("demo-shop", "staff-test", text, 1) == 2
    assert repository.get_return_policy(home).evidence_id == "demo-shop:return-policy:v2"
    repository.initialize()

    service.record_inbound_message(home, "return", "怎么退货")
    assert service.dispatch_next_delivery()
    assert service.list_messages(home)[-1].text == text
    with connect(test_database_url) as connection:
        versions = connection.execute("""SELECT version, content, updated_by FROM shop_policy_versions
            WHERE shop_id = 'demo-shop' AND policy_key = 'return' ORDER BY version""").fetchall()
    assert versions == [(1, original.text, None), (2, text, "staff-test")]


def test_desk_shows_policy_change_handoff_and_model_uses_new_version(test_database_url, monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    text = "请在售后页面查看退货地址。"

    class EditingModel:
        def count_input_tokens(self, request):
            return 300

        async def generate(self, request):
            payload = json.loads(request.user_content)
            evidence = payload["evidence"][0]
            if evidence["evidence_id"].endswith(":v1"):
                await asyncio.to_thread(repository.save_return_policy, "demo-shop", "staff-test", text, 1)
            return ModelResult(payload={
                "scene": "after_sale", "action": "reply", "text": evidence["text"],
                "evidence_ids": [evidence["evidence_id"]],
            }, output_tokens=20)

    service = ConversationService(
        repository, model=EditingModel(), agent_limits=AgentLimits(turn_seconds=30, model_seconds=10),
    )
    home = service.create_conversation()
    service.record_inbound_message(home, "before", "怎么退货")
    assert asyncio.run(service.process_next_agent_turn())
    assert not service.dispatch_next_delivery()
    waiting, = repository.list_desk_conversations("demo-shop", "waiting_human", 30, 0)
    assert waiting["conversation_id"] == home
    assert waiting["handoff_reason"] == "引用的业务事实已变化或无法核实"

    reception = service.take_over_conversation(home, "demo-shop", "staff-test")
    handoff = repository.read_desk_conversation(home, "demo-shop")
    assert handoff["desk_mode"] == "human" and handoff["handoff_reason"] == waiting["handoff_reason"]
    service.resume_auto(home, "demo-shop", "staff-test", reception.reception_version)
    service.record_inbound_message(home, "after", "怎么退货")
    assert asyncio.run(service.process_next_agent_turn())
    assert service.dispatch_next_delivery()
    assert service.list_messages(home)[-1].text == text


def test_staff_password_login_cookie_session_and_logout(configure_test_database, monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_STAFF_DEFAULT_USERNAME", "merchant-owner")
    monkeypatch.setenv("BUSSINESS_AGENT_STAFF_DEFAULT_PASSWORD", "SecretPass!23")
    monkeypatch.setenv("BUSSINESS_AGENT_STAFF_DEFAULT_NAME", "百货店长")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop")
    monkeypatch.delenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", raising=False)

    with TestClient(app) as client:
        page = client.get("/desk")
        assert page.status_code == 200
        assert 'id="staff-username"' in page.text and 'id="staff-password"' in page.text
        assert client.get("/api/v1/auth/me").status_code == 401

        wrong = client.post(
            "/api/v1/auth/login",
            json={"username": "merchant-owner", "password": "wrong-password"},
        )
        assert wrong.status_code == 401

        login = client.post(
            "/api/v1/auth/login",
            json={"username": "merchant-owner", "password": "SecretPass!23", "remember": True},
        )
        assert login.status_code == 200
        assert login.json() == {
            "username": "merchant-owner",
            "display_name": "百货店长",
            "shop_id": "demo-shop",
            "role": "owner",
        }
        assert "ba_staff_session=" in login.headers.get("set-cookie", "")

        # Subsequent requests succeed via HttpOnly cookie without Bearer header.
        me = client.get("/api/v1/auth/me")
        assert me.status_code == 200 and me.json()["display_name"] == "百货店长"
        settings = client.get("/api/v1/desk/settings")
        assert settings.status_code == 200 and settings.json()["shop_id"] == "demo-shop"

        out = client.post("/api/v1/auth/logout")
        assert out.status_code == 200 and out.json() == {"ok": True}
        assert client.get("/api/v1/auth/me").status_code == 401
        assert client.get("/api/v1/desk/settings").status_code == 401
