"""Monta o app: cria as dependências (WhatsApp, agente, agenda) e registra as rotas.

Rodar: uv run uvicorn app.main:app --reload --port 8000
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from langgraph.checkpoint.memory import InMemorySaver

from app.agent.graph import build_graph
from app.agent.llm import build_chat_model
from app.agent.prompts import PromptFile
from app.agent.tools.scheduling import build_scheduling_tools
from app.api import oauth as oauth_routes
from app.api import webhook as webhook_routes
from app.config import Settings, build_calendar, get_settings
from app.integrations.google.calendar import GoogleCalendarClient
from app.integrations.google.oauth import GoogleOAuth
from app.whatsapp.client import UazapiClient
from app.whatsapp.inbox import Inbox

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("app")


def _build_inbox(settings: Settings, calendar: GoogleCalendarClient | None, uazapi: UazapiClient) -> Inbox:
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

    graph = build_graph(
        model,
        uazapi,
        prompt=prompt,
        tools=tools,
        # As tools só entram quando a agenda estiver conectada (pode acontecer com o app no ar).
        scheduling_available=lambda: calendar is not None and calendar.connected,
        history_limit=settings.history_limit,
        # InMemorySaver: histórico some ao reiniciar. Trocar por um checkpointer persistente depois.
        checkpointer=InMemorySaver(),
    )
    return Inbox(graph, uazapi, debounce_seconds=settings.debounce_seconds)


def create_app(
    settings: Settings | None = None,
    inbox: Inbox | None = None,
    *,
    calendar: GoogleCalendarClient | None = None,
    oauth: GoogleOAuth | None = None,
) -> FastAPI:
    """Os parâmetros permitem injetar dependências nos testes; em produção, tudo vem do ambiente."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        current = settings or get_settings()
        owned: list = []  # recursos criados aqui e fechados no desligamento

        agenda = calendar
        if agenda is None and current.google_configured:
            agenda = build_calendar(current)
            owned.append(agenda)
        google_oauth = oauth
        if google_oauth is None and current.google_configured:
            google_oauth = GoogleOAuth(client_id=current.google_client_id, client_secret=current.google_client_secret)
            owned.append(google_oauth)

        current_inbox = inbox
        if current_inbox is None:
            uazapi = UazapiClient(current.uazapi_base_url, current.uazapi_token)
            owned.append(uazapi)
            current_inbox = _build_inbox(current, agenda, uazapi)

        app.state.settings = current
        app.state.calendar = agenda
        app.state.oauth = google_oauth
        app.state.inbox = current_inbox
        yield
        for resource in owned:
            await resource.aclose()

    app = FastAPI(title="WhatsApp bot (UAZAPI + LangGraph + Claude)", lifespan=lifespan)

    @app.get("/health")
    async def health(request: Request) -> dict:
        agenda = request.app.state.calendar
        return {"status": "ok", "calendar_connected": bool(agenda and agenda.connected)}

    app.include_router(webhook_routes.router)
    app.include_router(oauth_routes.router)
    return app


app = create_app()
