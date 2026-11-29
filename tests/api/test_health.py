from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.fakes import FakeModel, make_inbox


def test_health_reports_database_disabled_without_url():
    settings = Settings(
        uazapi_base_url="http://x", uazapi_token="t", prompt_file="", history_limit=20, reply_to_groups=False
    )
    inbox, _ = make_inbox(FakeModel())
    with TestClient(create_app(settings=settings, inbox=inbox)) as client:
        body = client.get("/health").json()
    assert body == {"status": "ok", "calendar_connected": False, "database": "disabled"}
