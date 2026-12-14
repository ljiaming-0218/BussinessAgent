"""HTTP contract and repository transaction tests. No credentials, network or real channel."""
from contextlib import contextmanager
from datetime import UTC, datetime
from itertools import count
import json
from pathlib import Path
import sqlite3
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from database.repository import ConversationReception, ConversationRepository
from routes.copilot import router
from server.staff import DemoStaff, require_demo_staff


CASES = json.loads((Path(__file__).parent / "fixtures" / "copilot_atomic.json").read_text("utf8"))
CID = UUID(int=1)


class LocalRepository(ConversationRepository):
    """Keep production SQL and route, substitute SQLite dialect, row lock and test staff only."""

    def __init__(self, case):
        self.assigned = case.get("assigned", "staff")
        self.db = db = sqlite3.connect(":memory:", check_same_thread=False)
        ticks = count()
        db.create_function("clock_timestamp", 0, lambda: datetime(2026, 1, 1, 0, 0, next(ticks), tzinfo=UTC).isoformat())
        db.row_factory = lambda cur, row: {
            column[0]: ([] if column[0] == "evidence_ids" else value)
            for column, value in zip(cur.description, row)
        }
        db.executescript('''
            CREATE TABLE copilot_suggestions (
                suggestion_id INTEGER PRIMARY KEY, conversation_id, shop_id, trigger_message_id, turn_task_id,
                operation_mode, triage_tag, priority, action, summary, draft_text, handoff_reason,
                image_summary, evidence_ids, safety_blocked DEFAULT 0, status DEFAULT 'pending',
                adopted_by, final_text, created_at, resolved_at);
            CREATE TABLE delivery_tasks (
                conversation_id, purpose, text, reception_version, human_message_id, staff_shop_id,
                staff_agent_id, staff_client_message_id, copilot_suggestion_id, copilot_action,
                UNIQUE(conversation_id,staff_shop_id,staff_agent_id,staff_client_message_id));
        ''')
        db.execute('''INSERT INTO copilot_suggestions
            (suggestion_id,conversation_id,shop_id,operation_mode,triage_tag,priority,action,summary,draft_text,created_at)
            VALUES(1,?,'shop','copilot','pre_sale_auto_safe','normal','reply','demo',?,clock_timestamp())''',
            (str(CID), case.get("draft", "demo answer")))
        if case.get("fail_update"):
            db.execute('''CREATE TRIGGER stop_update BEFORE UPDATE ON copilot_suggestions
                          BEGIN SELECT RAISE(ABORT,'synthetic failure'); END''')
        db.commit()

    @contextmanager
    def _connect(self):
        with self.db:
            yield self

    def execute(self, sql, args=()):
        return self.db.execute(sql.replace("%s", "?"), tuple(str(x) if isinstance(x, UUID) else x for x in args))

    def _require_staff_conversation(self, connection, conversation_id, shop_id):
        assert str(conversation_id) == str(CID) and shop_id == "shop"
        return ConversationReception(CID, "human", 7, self.assigned, None)


@pytest.mark.parametrize("case", CASES, ids=[case["case"] for case in CASES])
def test_adopt_contract(case):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_demo_staff] = lambda: DemoStaff("shop", "staff")
    app.state.conversation_repository = repo = LocalRepository(case)
    endpoint = "/api/v1/desk/copilot/{}/adopt".format(case.get("suggestion_id", 1))
    receipts = {}
    try:
        with TestClient(app, raise_server_exceptions=not case.get("fail_update")) as client:
            for step in case["steps"]:
                before = repo.execute("SELECT * FROM copilot_suggestions").fetchone()
                data = step["request"]
                response = client.post(endpoint, json=data)
                assert response.status_code == step["http"], response.text
                after = repo.execute("SELECT * FROM copilot_suggestions").fetchone()
                jobs = repo.execute("SELECT * FROM delivery_tasks").fetchall()
                assert len(jobs) == step["queued"]
                assert after["status"] == step["status"]
                if response.status_code != 200:
                    assert before == after
                elif not data["send"]:
                    assert response.json()["sent_message_id"] is None
                else:
                    key = data["client_message_id"]
                    mid = response.json()["sent_message_id"]
                    assert mid and any(job["human_message_id"] == mid and job["staff_client_message_id"] == key
                                       and job["text"] == data.get("final_text", "demo answer") for job in jobs)
                    if key in receipts:
                        assert receipts[key] == mid and before == after
                    else:
                        assert mid not in receipts.values()
                        receipts[key] = mid
    finally:
        repo.db.close()
