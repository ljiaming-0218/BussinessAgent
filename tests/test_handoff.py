import asyncio
import json
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient
from psycopg import connect

from agent.graph import AgentLimits, ModelResult
from database.repository import ConversationRepository
from server.main import app
from server.service import ConversationService


def test_takeover_api_requires_matching_staff_and_is_idempotent(configure_test_database, monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "staff-test-token")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_ID", "staff-test")
    headers = {"Authorization": "Bearer staff-test-token"}

    with TestClient(app) as client:
        home = client.post("/api/v1/demo/conversations")
        other = client.post("/api/v1/demo/conversations", json={"shop_id": "demo-shop-b"})
        assert home.status_code == other.status_code == 201
        path = f"/api/v1/conversations/{home.json()['conversation_id']}"
        assert client.post(f"{path}/takeover").status_code == 401
        assert client.post(f"{path}/takeover", headers={"Authorization": "Bearer invalid"}).status_code == 401
        assert client.post(
            f"/api/v1/conversations/{other.json()['conversation_id']}/takeover", headers=headers
        ).status_code == 404

        first = client.post(f"{path}/takeover", headers=headers)
        second = client.post(f"{path}/takeover", headers=headers)
        assert first.status_code == second.status_code == 200
        assert first.json() == second.json()
        assert first.json()["reception_mode"] == "human"
        assert first.json()["reception_version"] == 1
        assert first.json()["assigned_agent_id"] == "staff-test"

        monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_ID", "different-staff")
        assert client.post(f"{path}/takeover", headers=headers).status_code == 409


def test_takeover_cancels_pending_auto_replies_and_keeps_in_flight_receipt(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    service = ConversationService(repository)
    conversation_id = service.create_conversation()
    first = service.record_inbound_message(conversation_id, "first", "大号多大")
    second = service.record_inbound_message(conversation_id, "second", "大号多大")
    dispatching = repository.claim_next_delivery()
    assert dispatching is not None

    reception = service.take_over_conversation(conversation_id, "demo-shop", "staff-test")
    assert reception.reception_version == 1
    post_takeover = service.record_inbound_message(conversation_id, "third", "大号多大")
    assert repository.claim_next_delivery() is None
    repository.finish_delivery(dispatching.task_id, "sent", channel_message_id="in-flight-receipt")

    with connect(test_database_url) as connection:
        deliveries = connection.execute(
            """SELECT trigger_message_id, status, last_error FROM delivery_tasks
               WHERE conversation_id = %s ORDER BY task_id""", (conversation_id,),
        ).fetchall()
    assert deliveries == [(first, "sent", None), (second, "canceled", "human_takeover")]
    history = service.list_messages(conversation_id)
    assert [item.message_id for item in history if item.direction == "inbound"] == [first, second, post_takeover]
    assert [item.channel_message_id for item in history if item.direction == "outbound"] == ["in-flight-receipt"]


def test_human_reply_and_resume_require_the_current_assignment(configure_test_database, monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "staff-test-token")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_ID", "staff-test")
    headers = {"Authorization": "Bearer staff-test-token"}

    with TestClient(app) as client:
        chat = client.post("/api/v1/demo/conversations")
        other = client.post("/api/v1/demo/conversations", json={"shop_id": "demo-shop-b"})
        assert chat.status_code == other.status_code == 201
        path = f"/api/v1/conversations/{chat.json()['conversation_id']}"
        other_path = f"/api/v1/conversations/{other.json()['conversation_id']}"
        human = {"client_message_id": "staff-reply", "text": "你好，我来帮你查。", "reception_version": 1}
        resume = {"reception_version": 1}
        assert client.post(f"{path}/human-messages", json=human).status_code == 401
        assert client.post(f"{path}/resume-auto", json=resume).status_code == 401
        assert client.post(f"{other_path}/human-messages", json=human, headers=headers).status_code == 404
        assert client.post(f"{other_path}/resume-auto", json=resume, headers=headers).status_code == 404
        assert client.post(f"{path}/human-messages", json=human, headers=headers).status_code == 409
        assert client.post(f"{path}/takeover", headers=headers).json()["reception_version"] == 1
        assert client.post(f"{path}/human-messages", json={**human, "text": " "}, headers=headers).status_code == 422

        monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_ID", "another-staff")
        assert client.post(f"{path}/human-messages", json=human, headers=headers).status_code == 409
        assert client.post(f"{path}/resume-auto", json=resume, headers=headers).status_code == 409
        monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_ID", "staff-test")

        old = {"client_message_id": "old-customer", "text": "大号多大"}
        old_response = client.post(f"{path}/messages", json=old)
        assert old_response.status_code == 201
        accepted = client.post(f"{path}/human-messages", json=human, headers=headers)
        assert accepted.status_code == 202
        conflict = client.post(f"{path}/human-messages", json={**human, "text": "不同内容"}, headers=headers)
        assert conflict.status_code == 409
        resumed = client.post(f"{path}/resume-auto", json=resume, headers=headers)
        assert resumed.status_code == 200
        assert resumed.json()["reception_mode"] == "auto"
        assert resumed.json()["reception_version"] == 2
        assert client.post(f"{path}/resume-auto", json=resume, headers=headers).json() == resumed.json()

        retried = client.post(f"{path}/human-messages", json=human, headers=headers)
        assert retried.status_code == 202
        assert retried.json() == accepted.json()
        assert client.post(f"{path}/messages", json=old).json() == old_response.json()
        assert client.post(f"{path}/messages", json={**old, "client_message_id": "new-customer"}).status_code == 201

        deadline = monotonic() + 5
        while monotonic() < deadline:
            messages = client.get(f"{path}/messages").json()["items"]
            outgoing = [item for item in messages if item["direction"] == "outbound"]
            if len(outgoing) == 2:
                break
            sleep(0.05)
        else:
            pytest.fail("Expected the human reply and the automatic reply to be delivered")
        assert [(item["source"], item["text"], item["delivery_status"]) for item in outgoing] == [
            ("human", human["text"], "sent"), ("assistant", "大号 60 × 40 厘米", "sent"),
        ]
        assert outgoing[0]["message_id"] == accepted.json()["message_id"]

        assert client.post(f"{path}/takeover", headers=headers).json()["reception_version"] == 3
        assert client.post(f"{path}/resume-auto", json=resume, headers=headers).status_code == 409
        assert client.post(
            f"{path}/human-messages", json={**human, "client_message_id": "stale-staff-reply"}, headers=headers
        ).status_code == 409


def test_accepted_human_reply_can_dispatch_after_resuming_auto(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    service = ConversationService(repository)
    conversation_id = service.create_conversation()
    reception = service.take_over_conversation(conversation_id, "demo-shop", "staff-test")
    message_id = service.send_human_message(
        conversation_id, "demo-shop", "staff-test", reception.reception_version, "first", "我已记录你的问题。"
    )
    service.resume_auto(conversation_id, "demo-shop", "staff-test", reception.reception_version)
    assert service.dispatch_next_delivery()
    assert not service.dispatch_next_delivery()
    sent, = service.list_messages(conversation_id)
    assert (sent.message_id, sent.source, sent.delivery_status) == (message_id, "human", "sent")


def test_takeover_blocks_an_old_model_result_even_if_conversation_is_auto_again(test_database_url, monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    repository = ConversationRepository(test_database_url)
    repository.initialize()

    async def scenario():
        model_started = asyncio.Event()
        release_model = asyncio.Event()

        class DelayedModel:
            def count_input_tokens(self, request):
                return 300

            async def generate(self, request):
                model_started.set()
                await release_model.wait()
                payload = json.loads(request.user_content)
                evidence = payload["evidence"][0]
                return ModelResult(payload={
                    "scene": payload["scene"], "action": "reply", "text": evidence["text"],
                    "evidence_ids": [evidence["evidence_id"]],
                }, output_tokens=30)

        service = ConversationService(
            repository, model=DelayedModel(), agent_limits=AgentLimits(turn_seconds=30, model_seconds=15)
        )
        conversation_id = service.create_conversation()
        first = service.record_inbound_message(conversation_id, "before", "大号多大")
        first_turn = asyncio.create_task(service.process_next_agent_turn())
        try:
            await asyncio.wait_for(model_started.wait(), timeout=5)
            queued = service.record_inbound_message(conversation_id, "queued", "查物流")
            reception = service.take_over_conversation(conversation_id, "demo-shop", "staff-test")
            assert reception.reception_version == 1
            during = service.record_inbound_message(conversation_id, "during", "大号多大")
            resumed = service.resume_auto(conversation_id, "demo-shop", "staff-test", reception.reception_version)
            assert resumed.reception_version == 2
        finally:
            release_model.set()
            await first_turn

        assert service.record_inbound_message(conversation_id, "during", "大号多大") == during
        assert repository.claim_next_agent_turn() is None
        assert repository.claim_next_delivery() is None
        with connect(test_database_url) as connection:
            turns = connection.execute(
                """SELECT trigger_message_id, status, reception_version FROM agent_turns
                   WHERE conversation_id = %s ORDER BY task_id""", (conversation_id,),
            ).fetchall()
        assert turns == [(first, "handoff", 0), (queued, "handoff", 0)]

    asyncio.run(scenario())
