"""Explicit online smoke check: python -X utf8 -m scripts.verify_p0_model.

Uses a temporary PostgreSQL schema and the real model; never edits the normal
shop data. Requires the TEST_DATABASE_URL and text model settings in .env.
"""
import json
import os
from time import monotonic, sleep
from uuid import uuid4

from dotenv import load_dotenv
from fastapi.testclient import TestClient
from psycopg import connect, sql
from psycopg.conninfo import make_conninfo

from agent.graph import AgentLimits
from agent.model_client import OpenAICompatibleModel
from server.main import app


def main() -> int:
    load_dotenv()
    database_url = os.environ.get("BUSSINESS_AGENT_TEST_DATABASE_URL")
    if not database_url:
        raise SystemExit("Set BUSSINESS_AGENT_TEST_DATABASE_URL first.")
    schema = f"p0_smoke_{uuid4().hex}"
    with connect(database_url, autocommit=True, connect_timeout=5) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    model_calls = []
    original_generate = OpenAICompatibleModel.generate

    async def tracked_generate(self, request):
        model_calls.append(json.loads(request.user_content))
        return await original_generate(self, request)

    overrides = {
        "BUSSINESS_AGENT_DATABASE_URL": make_conninfo(database_url, options=f"-c search_path={schema}"),
        "BUSSINESS_AGENT_ENABLE_MODEL": "true",
        "BUSSINESS_AGENT_WECHAT_KF_ENABLED": "false",
        "BUSSINESS_AGENT_DEMO_STAFF_TOKEN": uuid4().hex,
        "BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID": "demo-shop",
        "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false",
    }
    previous = {key: os.environ.get(key) for key in overrides}
    os.environ.update(overrides)
    OpenAICompatibleModel.generate = tracked_generate
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/desk/products",
                headers={"Authorization": f"Bearer {overrides['BUSSINESS_AGENT_DEMO_STAFF_TOKEN']}"},
                json={"source_url": "https://shop.example/p0-smoke", "title": "P0验收背包",
                      "facts": [{"aliases": ["重量", "多重"], "text": "净重 420 克"}], "expected_version": 0},
            )
            response.raise_for_status()
            product_id = response.json()["product_id"]
            created = client.post("/api/v1/demo/conversations", json={})
            created.raise_for_status()
            conversation = created.json()["conversation_id"]
            path = f"/api/v1/conversations/{conversation}/messages"
            client.post(path, json={"client_message_id": "p0-real", "text": "P0验收背包多重？"}).raise_for_status()
            deadline = monotonic() + AgentLimits.from_env().turn_seconds + 5
            detail = {}
            while monotonic() < deadline:
                detail = app.state.conversation_repository.read_desk_conversation(conversation, "demo-shop")
                replies = [row for row in client.get(path).json()["items"] if row["direction"] == "outbound"]
                if replies or detail["desk_mode"] == "waiting_human":
                    break
                sleep(0.1)
            evidence_id = f"catalog:{product_id}:faq1:v1"
            passed = (
                len(model_calls) == 1 and bool(replies) and replies[-1]["text"] == "净重 420 克"
                and any(item["evidence_id"] == evidence_id for item in model_calls[0]["evidence"])
                and detail["deliveries"][0]["status"] == "sent"
            )
            print(json.dumps({"passed": passed, "model_calls": len(model_calls),
                              "desk_mode": detail.get("desk_mode"), "temporary_schema": True}, ensure_ascii=False))
            return 0 if passed else 1
    finally:
        OpenAICompatibleModel.generate = original_generate
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        with connect(database_url, autocommit=True, connect_timeout=5) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


if __name__ == "__main__":
    raise SystemExit(main())
