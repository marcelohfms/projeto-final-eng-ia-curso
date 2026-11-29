"""Conexão da agenda Google pelo app: /oauth/google/start e /oauth/google/callback.

As rotas só existem (senão 404) com GOOGLE_OAUTH_CLIENT_ID/SECRET e OAUTH_ADMIN_TOKEN definidos.
"""

import hmac
import html
import logging
from urllib.parse import parse_qs

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import Settings
from app.integrations.google.calendar import GoogleCalendarClient
from app.integrations.google.oauth import GoogleOAuth, OAuthError, TokenStore

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/oauth/google")


def _page(title: str, body: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(
        f"""<!doctype html><html lang="pt-br"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:560px;margin:3rem auto;padding:0 1rem;line-height:1.5}}
input,button{{font:inherit;padding:.5rem .75rem}}code{{word-break:break-all;background:#f2f2f2;padding:.1rem .3rem}}</style>
</head><body><h1>{html.escape(title)}</h1>{body}</body></html>""",
        status_code=status_code,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


def _require_oauth(request: Request) -> tuple[Settings, GoogleCalendarClient, GoogleOAuth]:
    settings: Settings = request.app.state.settings
    calendar: GoogleCalendarClient | None = request.app.state.calendar
    oauth: GoogleOAuth | None = request.app.state.oauth
    if calendar is None or oauth is None or not settings.oauth_admin_token:
        raise HTTPException(status_code=404)
    return settings, calendar, oauth


def _redirect_uri(request: Request, settings: Settings) -> str:
    return settings.google_oauth_redirect_uri or str(request.url_for("google_oauth_callback"))


@router.get("/start")
async def google_oauth_form(request: Request) -> HTMLResponse:
    _, calendar, _ = _require_oauth(request)
    status = "conectada" if calendar.connected else "ainda não conectada"
    return _page(
        "Conectar agenda Google",
        f"""<p>Agenda {status}. Entre com a chave de administrador e, no Google, use a conta dona da agenda.</p>
<form method="post"><input type="password" name="key" placeholder="OAUTH_ADMIN_TOKEN" required autofocus>
<button type="submit">Continuar no Google</button></form>""",
    )


@router.post("/start")
async def google_oauth_start(request: Request):
    settings, _, oauth = _require_oauth(request)
    # Chave no corpo do formulário (não na URL), para não aparecer em logs de acesso.
    form = parse_qs((await request.body()).decode())
    key = (form.get("key") or [""])[0]
    if not hmac.compare_digest(key, settings.oauth_admin_token):
        return _page("Chave inválida", '<p><a href="/oauth/google/start">Tentar de novo</a></p>', status_code=403)
    return RedirectResponse(oauth.authorization_url(_redirect_uri(request, settings)), status_code=303)


@router.get("/callback", name="google_oauth_callback")
async def google_oauth_callback(
    request: Request, code: str | None = None, state: str | None = None, error: str | None = None
) -> HTMLResponse:
    settings, calendar, oauth = _require_oauth(request)
    if error or not code or not state:
        message = html.escape(error or "Resposta incompleta do Google.")
        return _page("Autorização não concluída", f"<p>{message}</p>", status_code=400)
    try:
        refresh_token = await oauth.exchange(code, state)
    except OAuthError as exc:
        return _page("Autorização não concluída", f"<p>{html.escape(str(exc))}</p>", status_code=400)

    calendar.set_refresh_token(refresh_token)
    persisted = TokenStore(settings.google_token_file).save(refresh_token)
    logger.info("Agenda Google conectada via OAuth (token salvo em arquivo: %s)", persisted)
    if persisted:
        body = "<p>Pronto. A agenda já está ligada ao bot e o acesso fica salvo entre deploys.</p>"
    else:
        body = f"""<p>A agenda já está ligada ao bot, mas o acesso <strong>não foi salvo</strong>: sem
<code>GOOGLE_TOKEN_FILE</code>, ele se perde no próximo deploy.</p>
<p>Copie o valor abaixo para a variável <code>GOOGLE_REFRESH_TOKEN</code> no Easypanel. Ele é secreto
e não será mostrado de novo.</p><p><code>{html.escape(refresh_token)}</code></p>"""
    return _page("Agenda conectada", body)
