import json
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from app.config import Settings
from app.integrations.google.calendar import GoogleCalendarClient
from app.integrations.google.oauth import GoogleOAuth
from app.main import create_app
from tests.fakes import (
    GOOD,
    REDIRECT,
    token_endpoint,
)

ADMIN = "chave-admin"


class DummyInbox:
    async def handle(self, incoming):
        pass


def make_client(tmp_path, *, token_file=True, admin=ADMIN, payload=GOOD):
    settings = Settings(
        uazapi_base_url="http://x", uazapi_token="t", prompt_file="", history_limit=20, reply_to_groups=False,
        google_client_id="cid", google_client_secret="sec", oauth_admin_token=admin,
        google_token_file=str(tmp_path / "google_token.json") if token_file else "",
        google_oauth_redirect_uri=REDIRECT,
    )  # fmt: skip
    calendar = GoogleCalendarClient(client_id="cid", client_secret="sec")
    oauth = GoogleOAuth(client_id="cid", client_secret="sec", http=token_endpoint(payload))
    app = create_app(settings=settings, inbox=DummyInbox(), calendar=calendar, oauth=oauth)
    return TestClient(app, follow_redirects=False), calendar


def start_flow(client) -> str:
    r = client.post("/oauth/google/start", content="key=" + ADMIN,
                    headers={"content-type": "application/x-www-form-urlencoded"})  # fmt: skip
    assert r.status_code == 303
    location = r.headers["location"]
    assert location.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    return parse_qs(urlparse(location).query)["state"][0]


def test_oauth_routes_hidden_without_admin_token(tmp_path):
    client, _ = make_client(tmp_path, admin="")
    with client:
        assert client.get("/oauth/google/start").status_code == 404
        assert client.get("/oauth/google/callback?code=x&state=y").status_code == 404


def test_start_requires_admin_key(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        assert client.get("/oauth/google/start").status_code == 200
        r = client.post("/oauth/google/start", content="key=errada",
                        headers={"content-type": "application/x-www-form-urlencoded"})  # fmt: skip
        assert r.status_code == 403


def test_full_flow_connects_and_persists(tmp_path):
    client, calendar = make_client(tmp_path)
    with client:
        assert client.get("/health").json()["calendar_connected"] is False
        state = start_flow(client)
        r = client.get(f"/oauth/google/callback?code=abc&state={state}")
        assert r.status_code == 200 and "Agenda conectada" in r.text
        assert "refresh-123" not in r.text  # salvo em arquivo: não exibe o segredo
        assert calendar.connected
        assert client.get("/health").json()["calendar_connected"] is True
    assert json.loads((tmp_path / "google_token.json").read_text())["refresh_token"] == "refresh-123"


def test_flow_without_token_file_shows_token_once(tmp_path):
    client, calendar = make_client(tmp_path, token_file=False)
    with client:
        state = start_flow(client)
        r = client.get(f"/oauth/google/callback?code=abc&state={state}")
    assert "GOOGLE_REFRESH_TOKEN" in r.text and "refresh-123" in r.text
    assert r.headers["cache-control"] == "no-store"
    assert calendar.connected


def test_callback_rejects_forged_state_and_google_error(tmp_path):
    client, calendar = make_client(tmp_path)
    with client:
        assert client.get("/oauth/google/callback?code=abc&state=forjado").status_code == 400
        assert client.get("/oauth/google/callback?error=access_denied").status_code == 400
    assert not calendar.connected
