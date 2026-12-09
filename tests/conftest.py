from os import getenv
from pathlib import Path
from uuid import uuid4

import pytest
from dotenv import load_dotenv
from psycopg import connect, sql
from psycopg.conninfo import make_conninfo


@pytest.fixture
def test_database_url(monkeypatch):
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    database_url = getenv("BUSSINESS_AGENT_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set BUSSINESS_AGENT_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    schema = f"test_{uuid4().hex}"
    with connect(database_url, autocommit=True, connect_timeout=5) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

    # Repository instances now own pools, including ones constructed directly by tests.
    from database.repository import ConversationRepository
    repositories = []
    original_init = ConversationRepository.__init__

    def tracked_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        repositories.append(self)

    monkeypatch.setattr(ConversationRepository, "__init__", tracked_init)
    try:
        yield make_conninfo(database_url, options=f"-c search_path={schema}")
    finally:
        for repository in repositories:
            repository.close()
        with connect(database_url, autocommit=True, connect_timeout=5) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def configure_test_database(test_database_url, monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_DATABASE_URL", test_database_url)
    monkeypatch.setenv("BUSSINESS_AGENT_ENABLE_MODEL", "false")
