import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.google_calendar import SCOPES, GoogleCalendarClient
from app.google_oauth import GoogleOAuth, OAuthError, TokenStore
from app.main import create_app

REDIRECT = "https://bot.example/oauth/google/callback"
ADMIN = "chave-admin"


def token_endpoint(payload: dict, status: int = 200, seen: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(parse_qs(request.content.decode()))
        return httpx.Response(status, json=payload)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


GOOD = {"access_token": "a", "refresh_token": "refresh-123", "scope": " ".join(SCOPES), "expires_in": 3600}


def test_token_store_roundtrip_and_permissions(tmp_path):
    store = TokenStore(str(tmp_path / "sub" / "google_token.json"))
    assert store.load() is None
    assert store.save("refresh-123") is True
    assert store.load() == "refresh-123"
    assert (store.path.stat().st_mode & 0o777) == 0o600


def test_token_store_without_path_does_not_persist():
    assert TokenStore(None).save("x") is False
    assert TokenStore("").load() is None


def test_authorization_url_params():
    oauth = GoogleOAuth(client_id="cid", client_secret="sec")
    params = parse_qs(urlparse(oauth.authorization_url(REDIRECT)).query)
    assert params["client_id"] == ["cid"]
    assert params["redirect_uri"] == [REDIRECT]
    assert params["scope"] == [" ".join(SCOPES)]
    assert params["access_type"] == ["offline"] and params["prompt"] == ["consent"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["state"][0]


async def test_exchange_uses_same_redirect_and_verifier_and_state_is_single_use():
    seen: list = []
    oauth = GoogleOAuth(client_id="cid", client_secret="sec", http=token_endpoint(GOOD, seen=seen))
    state = parse_qs(urlparse(oauth.authorization_url(REDIRECT)).query)["state"][0]

    assert await oauth.exchange("code-1", state) == "refresh-123"
    sent = seen[0]
    assert sent["grant_type"] == ["authorization_code"] and sent["code"] == ["code-1"]
    assert sent["redirect_uri"] == [REDIRECT] and sent["code_verifier"][0]
    with pytest.raises(OAuthError):
        await oauth.exchange("code-1", state)  # state não pode ser reutilizado


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({**GOOD, "scope": "openid"}, 200),  # escopo da agenda não concedido
        ({k: v for k, v in GOOD.items() if k != "refresh_token"}, 200),  # sem refresh token
        ({"error": "invalid_grant"}, 400),
    ],
)
async def test_exchange_failures(payload, status):
    oauth = GoogleOAuth(client_id="cid", client_secret="sec", http=token_endpoint(payload, status))
    state = parse_qs(urlparse(oauth.authorization_url(REDIRECT)).query)["state"][0]
    with pytest.raises(OAuthError):
        await oauth.exchange("code", state)


async def test_exchange_rejects_unknown_state():
    with pytest.raises(OAuthError):
        await GoogleOAuth(client_id="c", client_secret="s").exchange("code", "forjado")


async def test_calendar_not_connected_until_token_set():
    calendar = GoogleCalendarClient(client_id="c", client_secret="s")
    assert not calendar.connected
    calendar.set_refresh_token("r")
    assert calendar.connected


# --- rotas ------------------------------------------------------------------------


class DummyBot:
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
    app = create_app(settings=settings, bot=DummyBot(), calendar=calendar, oauth=oauth)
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
