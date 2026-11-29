import pytest


@pytest.fixture(autouse=True)
def _langfuse_off(monkeypatch):
    """Os testes nunca mandam traces para o Langfuse, mesmo com LANGFUSE_* no .env."""
    monkeypatch.setenv("LANGFUSE_TRACING_ENABLED", "false")
