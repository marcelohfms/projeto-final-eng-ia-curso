"""Servidor HTTP: webhook da UAZAPI e conexão da agenda Google (OAuth).

Rodar: uv run uvicorn app.main:app --reload --port 8000
"""

import hmac
import html
import logging
from contextlib import asynccontextmanager
from urllib.parse import parse_qs

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from langgraph.checkpoint.memory import InMemorySaver

from app.bot import Bot
from app.config import Settings, build_calendar, get_settings
from app.google_calendar import GoogleCalendarClient
from app.google_oauth import GoogleOAuth, OAuthError, TokenStore
from app.graph import build_graph
from app.llm import build_chat_model
from app.prompts import PromptFile
from app.scheduling import build_scheduling_tools
from app.uazapi import UazapiClient
from app.webhook import parse_incoming

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("app")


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


def create_app(
    settings: Settings | None = None,
    bot: Bot | None = None,
    *,
    calendar: GoogleCalendarClient | None = None,
    oauth: GoogleOAuth | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal settings, bot, calendar, oauth
        settings = settings or get_settings()
        owned: list = []
        if calendar is None and settings.google_configured:
            calendar = build_calendar(settings)
            owned.append(calendar)
        if oauth is None and settings.google_configured:
            oauth = GoogleOAuth(client_id=settings.google_client_id, client_secret=settings.google_client_secret)
            owned.append(oauth)

        if bot is None:
            uazapi = UazapiClient(settings.uazapi_base_url, settings.uazapi_token)
            owned.append(uazapi)
            prompt = PromptFile.load(settings.prompt_file)
            logger.info("Prompt %s: modelo=%s effort=%s", prompt.name, prompt.model, prompt.effort)
            model = build_chat_model(model=prompt.model, effort=prompt.effort, max_tokens=prompt.max_tokens)
            tools = build_scheduling_tools(calendar, event_location=settings.calendar_event_location) if calendar else []
            if calendar is None:
                logger.warning("GOOGLE_OAUTH_* não configurado: bot rodando sem tools de agendamento")
            elif not calendar.connected:
                logger.warning("Agenda Google não conectada: acesse /oauth/google/start para autorizar")
            else:
                logger.info("Agenda Google conectada: %d tools de agendamento", len(tools))
            # InMemorySaver: histórico some ao reiniciar. Trocar por um checkpointer persistente depois.
            graph = build_graph(
                model,
                uazapi,
                prompt=prompt,
                tools=tools,
                # As tools só entram quando a agenda estiver conectada (pode acontecer com o app no ar).
                scheduling_available=lambda: calendar is not None and calendar.connected,
                history_limit=settings.history_limit,
                checkpointer=InMemorySaver(),
            )
            bot = Bot(graph, uazapi, debounce_seconds=settings.debounce_seconds)

        app.state.settings = settings
        app.state.bot = bot
        yield
        for resource in owned:
            await resource.aclose()

    app = FastAPI(title="WhatsApp bot (UAZAPI + LangGraph + Claude)", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "calendar_connected": bool(calendar and calendar.connected)}

    @app.post("/webhook")
    async def webhook(request: Request, background: BackgroundTasks) -> dict:
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="JSON inválido")
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Payload inválido")

        current: Settings = request.app.state.settings
        # O payload traz o token da instância: aceitamos apenas eventos da nossa instância.
        if not hmac.compare_digest(str(payload.get("token", "")), current.uazapi_token):
            raise HTTPException(status_code=403, detail="Token não reconhecido")

        incoming = parse_incoming(payload, reply_to_groups=current.reply_to_groups)
        if incoming is None:
            return {"status": "ignored"}

        logger.info("Mensagem recebida de %s (%s)", incoming.chat_id, incoming.message_id)
        # A UAZAPI pede 200 imediato: o LLM e o envio rodam depois da resposta HTTP.
        background.add_task(request.app.state.bot.handle, incoming)
        return {"status": "accepted"}

    # --- conexão da agenda Google ------------------------------------------------

    def _oauth_ready(current: Settings) -> bool:
        return oauth is not None and calendar is not None and bool(current.oauth_admin_token)

    def _redirect_uri(request: Request) -> str:
        current: Settings = request.app.state.settings
        return current.google_oauth_redirect_uri or str(request.url_for("google_oauth_callback"))

    @app.get("/oauth/google/start")
    async def google_oauth_form(request: Request) -> HTMLResponse:
        if not _oauth_ready(request.app.state.settings):
            raise HTTPException(status_code=404)
        status = "conectada" if calendar.connected else "ainda não conectada"
        return _page(
            "Conectar agenda Google",
            f"""<p>Agenda {status}. Entre com a chave de administrador e, no Google, use a conta dona da agenda.</p>
<form method="post"><input type="password" name="key" placeholder="OAUTH_ADMIN_TOKEN" required autofocus>
<button type="submit">Continuar no Google</button></form>""",
        )

    @app.post("/oauth/google/start")
    async def google_oauth_start(request: Request):
        current: Settings = request.app.state.settings
        if not _oauth_ready(current):
            raise HTTPException(status_code=404)
        # Chave no corpo do formulário (não na URL), para não aparecer em logs de acesso.
        form = parse_qs((await request.body()).decode())
        key = (form.get("key") or [""])[0]
        if not hmac.compare_digest(key, current.oauth_admin_token):
            return _page("Chave inválida", '<p><a href="/oauth/google/start">Tentar de novo</a></p>', status_code=403)
        return RedirectResponse(oauth.authorization_url(_redirect_uri(request)), status_code=303)

    @app.get("/oauth/google/callback", name="google_oauth_callback")
    async def google_oauth_callback(
        request: Request, code: str | None = None, state: str | None = None, error: str | None = None
    ) -> HTMLResponse:
        current: Settings = request.app.state.settings
        if not _oauth_ready(current):
            raise HTTPException(status_code=404)
        if error or not code or not state:
            return _page("Autorização não concluída", f"<p>{html.escape(error or 'Resposta incompleta do Google.')}</p>",
                         status_code=400)  # fmt: skip
        try:
            refresh_token = await oauth.exchange(code, state)
        except OAuthError as exc:
            return _page("Autorização não concluída", f"<p>{html.escape(str(exc))}</p>", status_code=400)

        calendar.set_refresh_token(refresh_token)
        persisted = TokenStore(current.google_token_file).save(refresh_token)
        logger.info("Agenda Google conectada via OAuth (token salvo em arquivo: %s)", persisted)
        if persisted:
            body = "<p>Pronto. A agenda já está ligada ao bot e o acesso fica salvo entre deploys.</p>"
        else:
            body = f"""<p>A agenda já está ligada ao bot, mas o acesso <strong>não foi salvo</strong>: sem
<code>GOOGLE_TOKEN_FILE</code>, ele se perde no próximo deploy.</p>
<p>Copie o valor abaixo para a variável <code>GOOGLE_REFRESH_TOKEN</code> no Easypanel. Ele é secreto
e não será mostrado de novo.</p><p><code>{html.escape(refresh_token)}</code></p>"""
        return _page("Agenda conectada", body)

    return app


app = create_app()
