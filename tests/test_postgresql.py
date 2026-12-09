import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from psycopg import connect

from database.migrate_sqlite import migrate_sqlite
from database.repository import AgentResolution, ConversationRepository, MessageRecord
from server.channels import DeliveryReceipt, LocalChannelAdapter
from server.service import ConversationService


def test_import_legacy_messages_preserves_ids_order_and_history(tmp_path, test_database_url):
    source = tmp_path / "legacy.sqlite3"
    conversation_id, inbound_id, reply_id = uuid4(), uuid4(), uuid4()
    timestamp = datetime(2026, 11, 28, tzinfo=UTC)
    with closing(sqlite3.connect(source)) as legacy, legacy:
        legacy.executescript("""
            CREATE TABLE conversations (conversation_id TEXT PRIMARY KEY);
            CREATE TABLE messages (
                sequence INTEGER PRIMARY KEY, message_id TEXT, conversation_id TEXT,
                direction TEXT, source TEXT, text TEXT, created_at TEXT,
                delivery_status TEXT, client_message_id TEXT, channel_message_id TEXT
            );
        """)
        legacy.execute("INSERT INTO conversations VALUES (?)", (str(conversation_id),))
        legacy.executemany(
            """INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (4, str(inbound_id), str(conversation_id), "inbound", "customer",
                 "大号多大", timestamp.isoformat(), None, "legacy-1", None),
                (6, str(reply_id), str(conversation_id), "outbound", "assistant",
                 "大号 60 × 40 厘米", timestamp.isoformat(), "sent", None, "local-old"),
            ],
        )

    source_before = source.read_bytes()
    assert migrate_sqlite(source, test_database_url) == {"conversations": (1, 0), "messages": (2, 0)}
    assert migrate_sqlite(source, test_database_url) == {"conversations": (0, 1), "messages": (0, 2)}
    assert source.read_bytes() == source_before

    repository = ConversationRepository(test_database_url)
    repository.initialize()
    restored = repository.list_messages(conversation_id)
    assert [record.message_id for record in restored] == [inbound_id, reply_id]
    assert restored[0].created_at == timestamp
    assert restored[1].text == "大号 60 × 40 厘米"
    assert restored[1].channel_message_id == "local-old"


@pytest.mark.parametrize("expired", [False, True], ids=["resumed", "expired"])
def test_agent_turn_recovery_preserves_deadline_and_idempotency(test_database_url, expired):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    conversation_id = ConversationService(repository).create_conversation()
    inbound = MessageRecord(
        message_id=uuid4(), direction="inbound", source="customer", text="大号尺寸",
        created_at=datetime.now(UTC), client_message_id="resume-agent-turn",
    )
    assert repository.record_inbound(
        conversation_id, inbound, None, str, agent_turn_seconds=120
    ) == inbound.message_id

    restarted = ConversationRepository(test_database_url)
    restarted.initialize()
    retried = replace(inbound, message_id=uuid4(), created_at=datetime.now(UTC))
    assert restarted.record_inbound(
        conversation_id, retried, None, str, agent_turn_seconds=240
    ) == inbound.message_id
    task = restarted.claim_next_agent_turn()
    assert task is not None
    assert task.deadline == inbound.created_at + timedelta(seconds=120)

    if expired:
        with connect(test_database_url) as connection:
            connection.execute("UPDATE agent_turns SET deadline = clock_timestamp() WHERE task_id = %s", (task.task_id,))

    def resolve(_):
        return AgentResolution("reply", delivery_text="大号 60 × 40 厘米")

    restarted.finish_agent_turn(task, None, None, resolve)
    restarted.finish_agent_turn(task, None, None, resolve)
    assert restarted.claim_next_agent_turn() is None
    service = ConversationService(restarted)
    assert service.dispatch_next_delivery() == (not expired)
    assert service.dispatch_next_delivery() is False

    with connect(test_database_url) as connection:
        rows = connection.execute(
            """SELECT turn.status, delivery.status FROM agent_turns turn
               LEFT JOIN delivery_tasks delivery USING (trigger_message_id)
               WHERE turn.conversation_id = %s""", (conversation_id,),
        ).fetchall()
    assert rows == ([('handoff', None)] if expired else [('reply', 'sent')])


def test_concurrent_duplicate_creates_one_reply_and_order_options_work(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    service = ConversationService(repository)
    conversation_id = service.create_conversation(multiple_orders=True)
    barrier = Barrier(2)

    def submit():
        barrier.wait(timeout=5)
        return service.record_inbound_message(conversation_id, "order-1", "订单到哪了")

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.submit(submit), executor.submit(submit)
        assert first.result(timeout=10) == second.result(timeout=10)

    assert service.dispatch_next_delivery()
    assert not service.dispatch_next_delivery()
    history = service.list_messages(conversation_id)
    assert len(history) == 2
    assert "1234" in history[-1].text and "5678" in history[-1].text

    service.record_inbound_message(conversation_id, "order-2", "尾号 5678")
    assert service.dispatch_next_delivery()
    assert "已签收" in service.list_messages(conversation_id)[-1].text
    service.record_inbound_message(conversation_id, "policy-1", "怎么退货")
    assert service.dispatch_next_delivery()
    assert "发起退货申请" in service.list_messages(conversation_id)[-1].text


def test_pending_replies_resume_in_order_after_restart(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    service = ConversationService(repository)
    conversation_id = service.create_conversation()
    first_id = service.record_inbound_message(conversation_id, "first", "大号多大")
    service.record_inbound_message(conversation_id, "second", "查物流")
    assert [message.direction for message in service.list_messages(conversation_id)] == [
        "inbound", "inbound",
    ]

    restarted_repository = ConversationRepository(test_database_url)
    restarted_repository.initialize()
    restarted = ConversationService(restarted_repository)
    assert restarted.record_inbound_message(conversation_id, "first", "大号多大") == first_id
    assert restarted.dispatch_next_delivery()
    assert restarted.dispatch_next_delivery()
    assert not restarted.dispatch_next_delivery()

    replies = [msg for msg in restarted.list_messages(conversation_id) if msg.direction == "outbound"]
    assert [msg.text for msg in replies] == ["大号 60 × 40 厘米", "你的订单最新物流状态：运输中。"]
    with connect(test_database_url) as connection:
        tasks = connection.execute(
            "SELECT status, attempt_count, channel_message_id FROM delivery_tasks ORDER BY task_id"
        ).fetchall()
    assert tasks == [("sent", 1, msg.channel_message_id) for msg in replies]
    assert all(msg.channel_message_id for msg in replies)


def test_failed_and_timed_out_deliveries_leave_no_outbound_message(test_database_url, monkeypatch):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    channel = LocalChannelAdapter()

    def prepare_delivery(text: str) -> DeliveryReceipt:
        if "60 × 40" in text:
            return DeliveryReceipt(ok=False, delivery_status="failed", error="rejected")
        raise TimeoutError

    monkeypatch.setattr(channel, "prepare_delivery", prepare_delivery)
    service = ConversationService(repository, channel)
    conversation_id = service.create_conversation()
    service.record_inbound_message(conversation_id, "failed", "大号多大")
    service.record_inbound_message(conversation_id, "timed-out", "查物流")
    assert service.dispatch_next_delivery()
    assert service.dispatch_next_delivery()
    assert not service.dispatch_next_delivery()
    assert [message.direction for message in service.list_messages(conversation_id)] == [
        "inbound", "inbound",
    ]
    with connect(test_database_url) as connection:
        tasks = connection.execute(
            "SELECT status, attempt_count, last_error FROM delivery_tasks ORDER BY task_id"
        ).fetchall()
    assert tasks == [("failed", 1, "rejected"), ("unknown", 1, "dispatch_timeout")]


def test_expired_and_interrupted_deliveries_are_not_sent(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    service = ConversationService(repository)
    conversation_id = service.create_conversation()
    other_conversation_id = service.create_conversation()
    service.record_inbound_message(conversation_id, "interrupted", "大号多大")
    expired_trigger_id = service.record_inbound_message(conversation_id, "expired", "查物流")
    service.record_inbound_message(other_conversation_id, "other", "查物流")

    interrupted = repository.claim_next_delivery()
    assert interrupted is not None and interrupted.conversation_id == conversation_id
    assert service.dispatch_next_delivery()
    assert not service.dispatch_next_delivery()
    with connect(test_database_url) as connection:
        connection.execute(
            "UPDATE delivery_tasks SET dispatch_deadline = CURRENT_TIMESTAMP WHERE task_id = %s",
            (interrupted.task_id,),
        )
        connection.execute(
            "UPDATE delivery_tasks SET expires_at = CURRENT_TIMESTAMP WHERE trigger_message_id = %s",
            (expired_trigger_id,),
        )

    restarted_repository = ConversationRepository(test_database_url)
    restarted_repository.finish_delivery(interrupted.task_id, "sent", channel_message_id="late-receipt")
    assert restarted_repository.claim_next_delivery() is None
    assert [message.direction for message in restarted_repository.list_messages(conversation_id)] == [
        "inbound", "inbound",
    ]
    with connect(test_database_url) as connection:
        tasks = connection.execute(
            """SELECT status, attempt_count, channel_message_id FROM delivery_tasks
               WHERE conversation_id = %s ORDER BY task_id""",
            (conversation_id,),
        ).fetchall()
    assert tasks == [("unknown", 1, None), ("canceled", 0, None)]
