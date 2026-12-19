import asyncio
import os
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis import asyncio as aioredis
from redis.exceptions import ConnectionError as RedisConnectionError

from database.redis_cache import RedisCache
from routes.conversations import router as conversations_router
from routes.desk import router as desk_router
from server.staff import DemoStaff, require_demo_staff


class FakeAsyncRedis:
    """Minimal in-memory async Redis stand-in for deterministic Cache-Aside & rate-limit tests."""

    def __init__(self, *, event_log: list[str] | None = None) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.event_log = event_log if event_log is not None else []

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.store[key] = value
        if ex is not None:
            self.ttls[key] = ex
        return True

    async def delete(self, key: str) -> int:
        self.event_log.append("redis_delete")
        self.ttls.pop(key, None)
        return 1 if self.store.pop(key, None) is not None else 0

    async def eval(self, script: str, numkeys: int, key: str, window: int) -> list[int]:
        assert numkeys == 1 and "INCR" in script and "EXPIRE" in script
        val = int(self.store.get(key, "0")) + 1
        self.store[key] = str(val)
        ttl = self.ttls.get(key, -1)
        if val == 1 or ttl < 0:
            self.ttls[key] = int(window)
            ttl = int(window)
        return [val, ttl]

    async def aclose(self) -> None:
        return None


class FailingAsyncRedis:
    """Simulates a disconnected Redis instance to verify graceful fail-open degradation."""

    async def get(self, key: str):
        raise RedisConnectionError("Redis unavailable")

    async def set(self, key: str, value: str, ex: int | None = None):
        raise RedisConnectionError("Redis unavailable")

    async def delete(self, key: str):
        raise RedisConnectionError("Redis unavailable")

    async def eval(self, script: str, numkeys: int, *args):
        raise RedisConnectionError("Redis unavailable")

    async def aclose(self) -> None:
        return None


class StubRepo:
    def __init__(self, *, event_log: list[str] | None = None) -> None:
        self.read_calls = 0
        self.auto_reply = True
        self.return_policy = "支持 7 天无理由退货。"
        self.policy_version = 1
        self.event_log = event_log if event_log is not None else []

    def read_desk_settings(self, shop_id: str) -> dict:
        self.read_calls += 1
        return {
            "auto_reply": self.auto_reply,
            "return_policy": self.return_policy,
            "policy_version": self.policy_version,
        }

    def set_shop_auto_reply(self, shop_id: str, enabled: bool) -> None:
        self.event_log.append("pg_write")
        self.auto_reply = enabled

    def save_return_policy(self, shop_id: str, agent_id: str, text: str, expected_version: int) -> int:
        self.event_log.append("pg_write")
        self.return_policy = text
        self.policy_version += 1
        return self.policy_version

    def read_conversation_rate_limit_identity(self, conversation_id) -> tuple[str, str] | None:
        return ("demo-shop", "customer-42")


class StubService:
    def __init__(self) -> None:
        self.inbound_calls = 0

    def record_inbound_message(self, **kwargs):
        self.inbound_calls += 1
        return uuid4()


def _build_test_app(
    cache: RedisCache, *, event_log: list[str] | None = None,
) -> tuple[FastAPI, StubRepo, StubService]:
    app = FastAPI()
    app.include_router(desk_router)
    app.include_router(conversations_router)
    repo = StubRepo(event_log=event_log)
    service = StubService()
    app.state.conversation_repository = repo
    app.state.conversation_service = service
    app.state.redis_cache = cache
    app.dependency_overrides[require_demo_staff] = lambda: DemoStaff(
        shop_id="demo-shop", agent_id="agent-1", username="admin", display_name="管理员", role="owner",
    )
    return app, repo, service


def test_redis_cache_hit_for_desk_settings() -> None:
    fake_redis = FakeAsyncRedis()
    cache = RedisCache(fake_redis, settings_ttl_seconds=120)
    app, repo, _ = _build_test_app(cache)

    with TestClient(app) as client:
        first = client.get("/api/v1/desk/settings")
        second = client.get("/api/v1/desk/settings")

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == second.json()
    assert repo.read_calls == 1
    assert RedisCache.desk_settings_key("demo-shop") in fake_redis.store


def test_redis_cache_invalidated_after_pg_write() -> None:
    events: list[str] = []
    fake_redis = FakeAsyncRedis(event_log=events)
    cache = RedisCache(fake_redis)
    app, repo, _ = _build_test_app(cache, event_log=events)

    with TestClient(app) as client:
        assert client.get("/api/v1/desk/settings").json()["return_policy"] == "支持 7 天无理由退货。"
        assert repo.read_calls == 1

        updated = client.post(
            "/api/v1/knowledge",
            json={"text": "签收 7 天内未拆封可退货。", "expected_version": 1},
        )
        assert updated.status_code == 200
        assert events == ["pg_write", "redis_delete"]
        assert RedisCache.desk_settings_key("demo-shop") not in fake_redis.store

        refreshed = client.get("/api/v1/desk/settings")
        assert refreshed.status_code == 200
        assert refreshed.json()["return_policy"] == "签收 7 天内未拆封可退货。"
        assert repo.read_calls == 2

        events.clear()
        toggled = client.patch("/api/v1/shops/demo-shop/auto-reply", json={"enabled": False})
        assert toggled.status_code == 200
        assert events == ["pg_write", "redis_delete"]
        assert client.get("/api/v1/desk/settings").json()["auto_reply"] is False


def test_inbound_rate_limit_returns_429() -> None:
    fake_redis = FakeAsyncRedis()
    cache = RedisCache(fake_redis, rate_limit_max=2, rate_limit_window_seconds=60)
    app, _, service = _build_test_app(cache)
    conv_id = uuid4()

    with TestClient(app) as client:
        r1 = client.post(f"/api/v1/conversations/{conv_id}/messages", json={"client_message_id": "m1", "text": "你好"})
        r2 = client.post(f"/api/v1/conversations/{conv_id}/messages", json={"client_message_id": "m2", "text": "多大"})
        r3 = client.post(f"/api/v1/conversations/{conv_id}/messages", json={"client_message_id": "m3", "text": "刷屏"})

    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r3.status_code == 429
    assert int(r3.headers["Retry-After"]) > 0
    assert service.inbound_calls == 2


def test_redis_outage_gracefully_degrades_to_pg() -> None:
    cache = RedisCache(FailingAsyncRedis(), rate_limit_max=1, rate_limit_window_seconds=60)
    app, repo, service = _build_test_app(cache)
    conv_id = uuid4()

    with TestClient(app) as client:
        s1 = client.get("/api/v1/desk/settings")
        k1 = client.post("/api/v1/knowledge", json={"text": "降级写入测试政策", "expected_version": 1})
        m1 = client.post(f"/api/v1/conversations/{conv_id}/messages", json={"client_message_id": "m1", "text": "你好"})
        m2 = client.post(f"/api/v1/conversations/{conv_id}/messages", json={"client_message_id": "m2", "text": "第二条"})

    assert s1.status_code == 200
    assert k1.status_code == 200
    assert m1.status_code == 201
    assert m2.status_code == 201
    assert repo.read_calls == 1
    assert service.inbound_calls == 2


def test_real_docker_redis_lua_rate_limit_and_cache_smoke() -> None:
    """Real Redis smoke test verifying Lua EVAL atomicity, TTL healing, and Cache-Aside."""
    redis_url = os.getenv("BUSSINESS_AGENT_REDIS_URL", "redis://127.0.0.1:56379/0").strip()
    if not redis_url:
        pytest.skip("BUSSINESS_AGENT_REDIS_URL is empty")

    async def _run() -> None:
        client = aioredis.from_url(
            redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
        )
        try:
            await client.ping()
        except Exception as exc:
            await client.aclose()
            pytest.skip(f"Local Docker Redis not reachable at {redis_url}: {type(exc).__name__}")

        shop_id = f"smoke-shop-{uuid4().hex[:8]}"
        customer_id = f"smoke-cust-{uuid4().hex[:8]}"
        cache = RedisCache(client, settings_ttl_seconds=30, rate_limit_max=2, rate_limit_window_seconds=15)
        settings_key = cache.desk_settings_key(shop_id)
        rl_key = cache.inbound_rate_limit_key(shop_id, customer_id)
        try:
            # 1. Cache-Aside round trip + invalidation
            assert await cache.get_desk_settings(shop_id) is None
            await cache.set_desk_settings(shop_id, {"auto_reply": True, "return_policy": "7天无理由", "policy_version": 1})
            assert await cache.get_desk_settings(shop_id) == {
                "auto_reply": True, "return_policy": "7天无理由", "policy_version": 1,
            }
            await cache.invalidate_desk_settings(shop_id)
            assert await cache.get_desk_settings(shop_id) is None

            # 2. Atomic Lua rate limit sets TTL on first hit and blocks on 3rd hit
            assert await cache.check_inbound_rate_limit(shop_id, customer_id) == (True, 0)
            ttl_after_first = await client.ttl(rl_key)
            assert 0 < ttl_after_first <= 15
            assert await cache.check_inbound_rate_limit(shop_id, customer_id) == (True, 0)
            allowed, retry_after = await cache.check_inbound_rate_limit(shop_id, customer_id)
            assert allowed is False
            assert 0 < retry_after <= 15

            # 3. TTL self-healing: even if a key lost its TTL (PERSIST), Lua restores EXPIRE atomically
            await client.persist(rl_key)
            assert await client.ttl(rl_key) == -1
            allowed2, retry_after2 = await cache.check_inbound_rate_limit(shop_id, customer_id)
            assert allowed2 is False
            assert 0 < retry_after2 <= 15
            assert 0 < await client.ttl(rl_key) <= 15
        finally:
            await client.delete(settings_key, rl_key)
            await cache.aclose()

    asyncio.run(_run())
