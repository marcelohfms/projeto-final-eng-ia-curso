"""Fluxo OAuth do Google (authorization code + PKCE) para conectar a agenda pelo app em produção.

    /oauth/google/start (form com OAUTH_ADMIN_TOKEN) -> Google -> /oauth/google/callback

O callback troca o código por um refresh token, que é entregue ao GoogleCalendarClient na hora
e salvo em GOOGLE_TOKEN_FILE (um volume persistente), se configurado.
"""

import base64
import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

from app.integrations.google.calendar import SCOPES, TOKEN_URL

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
STATE_TTL_SECONDS = 600


class OAuthError(Exception):
    pass


class TokenStore:
    """Guarda o refresh token num arquivo (volume do container). Sem caminho, não persiste."""

    def __init__(self, path: str | None) -> None:
        self.path = Path(path) if path else None

    def load(self) -> str | None:
        if not self.path or not self.path.exists():
            return None
        return json.loads(self.path.read_text()).get("refresh_token") or None

    def save(self, refresh_token: str) -> bool:
        if not self.path:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"refresh_token": refresh_token, "saved_at": int(time.time())}))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)
        return True


class GoogleOAuth:
    def __init__(self, *, client_id: str, client_secret: str, http: httpx.AsyncClient | None = None) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = http or httpx.AsyncClient(timeout=20.0)
        # state -> (code_verifier, redirect_uri, expira_em). Em memória: um único processo.
        self._pending: dict[str, tuple[str, str, float]] = {}

    def authorization_url(self, redirect_uri: str) -> str:
        now = time.monotonic()
        self._pending = {s: v for s, v in self._pending.items() if v[2] > now}
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        self._pending[state] = (verifier, redirect_uri, now + STATE_TTL_SECONDS)
        params = {
            "client_id": self._client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "access_type": "offline",  # pede refresh token
            "prompt": "consent",  # garante refresh token mesmo se a conta já autorizou antes
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return f"{AUTH_URL}?{urlencode(params)}"

    async def exchange(self, code: str, state: str) -> str:
        """Troca o código pelo refresh token. O `state` precisa ter sido emitido por authorization_url."""
        pending = self._pending.pop(state, None)
        if pending is None or pending[2] < time.monotonic():
            raise OAuthError("Link de autorização inválido ou expirado. Comece de novo em /oauth/google/start.")
        verifier, redirect_uri, _ = pending

        response = await self._http.post(
            TOKEN_URL,
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        if response.status_code != 200:
            raise OAuthError(f"O Google recusou a troca do código (HTTP {response.status_code}).")
        payload = response.json()
        granted = set(payload.get("scope", "").split())
        if not set(SCOPES) <= granted:
            raise OAuthError("A permissão de acesso à agenda não foi concedida. Marque a opção da agenda no consentimento.")
        refresh_token = payload.get("refresh_token")
        if not refresh_token:
            raise OAuthError("O Google não devolveu refresh token. Remova o acesso do app na conta Google e tente de novo.")
        return refresh_token

    async def aclose(self) -> None:
        await self._http.aclose()
