from urllib.parse import parse_qs, urlparse

import pytest

from app.integrations.google.calendar import SCOPES
from app.integrations.google.oauth import GoogleOAuth, OAuthError, TokenStore
from tests.fakes import (
    GOOD,
    REDIRECT,
    token_endpoint,
)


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
