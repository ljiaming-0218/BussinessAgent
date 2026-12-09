import asyncio
from unittest.mock import Mock

import pytest
from psycopg.errors import DivisionByZero

from database.repository import ConversationRepository
from server.main import app, lifespan, run_queue_worker


def test_pool_reuses_connection_and_rolls_back_failed_transaction(test_database_url):
    repository = ConversationRepository(test_database_url, max_size=1)
    try:
        with repository._connect() as connection:
            pid = connection.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"]
            connection.execute("CREATE TABLE rollback_probe (value int)")
        with pytest.raises(DivisionByZero):
            with repository._connect() as connection:
                connection.execute("INSERT INTO rollback_probe VALUES (1)")
                connection.execute("SELECT 1 / 0")
        with repository._connect() as connection:
            assert connection.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"] == pid
            assert connection.execute("SELECT count(*) AS n FROM rollback_probe").fetchone()["n"] == 0
        pool = repository._pool
        assert pool.get_stats()["pool_available"] == 1
    finally:
        repository.close()
    assert pool.closed


def test_worker_sweeps_less_often_than_claiming():
    async def scenario():
        stop = asyncio.Event()
        calls = {"claim": 0, "sweep": 0}

        async def claim():
            calls["claim"] += 1
            if calls["claim"] == 5:
                stop.set()
            return True

        async def sweep():
            calls["sweep"] += 1
            return 0

        await run_queue_worker("test", claim, stop, sweep_stale=sweep)
        assert calls == {"claim": 5, "sweep": 1}

    asyncio.run(scenario())


def test_startup_failure_closes_repository(monkeypatch):
    repository = Mock()
    repository.initialize.side_effect = RuntimeError("startup failed")
    monkeypatch.setenv("BUSSINESS_AGENT_DATABASE_URL", "postgresql://unused")
    monkeypatch.setattr("server.main.ConversationRepository", lambda _: repository)

    async def scenario():
        with pytest.raises(RuntimeError, match="startup failed"):
            async with lifespan(app):
                pytest.fail("startup must fail")

    asyncio.run(scenario())
    repository.close.assert_called_once()
