import os

import pytest
from fastapi.testclient import TestClient

from app.agent.prompts import DEFAULT_PROMPT_FILE
from app.config import Settings
from app.main import create_app


def _settings(url: str, **extra) -> Settings:
    return Settings(
        uazapi_base_url="http://uazapi.invalid", uazapi_token="t", prompt_file=str(DEFAULT_PROMPT_FILE), history_limit=20,
        reply_to_groups=False, database_url=url, **extra,
    )  # fmt: skip


def test_app_starts_with_database_and_reports_connected(monkeypatch):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL não definida")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-teste")
    import psycopg

    with TestClient(create_app(settings=_settings(url))) as client:
        assert client.get("/health").json()["database"] == "connected"
    with psycopg.connect(url) as conn:
        assert conn.execute("select count(*) from clinica.schema_migrations").fetchone()[0] > 0


def test_app_refuses_to_start_with_unreachable_database():
    settings = _settings("postgresql://u:p@127.0.0.1:1/x", database_open_timeout=1.0)
    with pytest.raises(Exception):
        with TestClient(create_app(settings=settings)):
            pass
