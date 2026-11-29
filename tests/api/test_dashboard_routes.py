from datetime import date

from fastapi.testclient import TestClient

from app.config import Settings
from app.db.dashboard import CachedDashboard
from app.main import create_app
from tests.fakes import FakeModel, make_inbox

SETTINGS = Settings(uazapi_base_url="http://x", uazapi_token="t", prompt_file="", history_limit=20, reply_to_groups=False)


class FakeSource:
    def __init__(self, error: Exception | None = None):
        self.calls: list[date] = []
        self.error = error

    async def snapshot(self, hoje: date) -> dict:
        self.calls.append(hoje)
        if self.error:
            raise self.error
        return {"hoje": hoje.isoformat(), "visao_geral": {"proximos_7_dias": 3}}


def _client(dashboard=None):
    inbox, _ = make_inbox(FakeModel())
    return TestClient(create_app(settings=SETTINGS, inbox=inbox, dashboard=dashboard))


def test_dashboard_is_404_without_database():
    with _client() as client:
        assert client.get("/painel").status_code == 404
        assert client.get("/painel/dados").status_code == 404


def test_dashboard_serves_page_and_data():
    source = FakeSource()
    cached = CachedDashboard(source, today=lambda: date(2026, 11, 30))
    with _client(cached) as client:
        page = client.get("/painel")
        data = client.get("/painel/dados").json()
    assert page.status_code == 200 and "Painel de gestão" in page.text
    assert data["visao_geral"] == {"proximos_7_dias": 3} and "gerado_em" in data


def test_dashboard_data_is_cached_until_ttl():
    now = [0.0]
    source = FakeSource()
    cached = CachedDashboard(source, ttl=300, clock=lambda: now[0], today=lambda: date(2026, 11, 30))
    with _client(cached) as client:
        client.get("/painel/dados")
        now[0] = 299
        client.get("/painel/dados")
        assert len(source.calls) == 1
        now[0] = 301
        client.get("/painel/dados")
    assert len(source.calls) == 2


def test_dashboard_data_returns_503_when_database_fails():
    cached = CachedDashboard(FakeSource(error=RuntimeError("db fora")))
    with _client(cached) as client:
        response = client.get("/painel/dados")
    assert response.status_code == 503
