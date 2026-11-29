"""Monta o app: cria as dependências (WhatsApp, agente, agenda) e registra as rotas.

Rodar: uv run uvicorn app.main:app --reload --port 8000
"""

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from langgraph.checkpoint.memory import InMemorySaver
from psycopg_pool import AsyncConnectionPool

from app import observability
from app.agent.graph import build_graph
from app.agent.llm import build_chat_model
from app.agent.prompts import PromptFile
from app.agent.tools.scheduling import build_scheduling_tools
from app.api import dashboard as dashboard_routes
from app.api import oauth as oauth_routes
from app.api import webhook as webhook_routes
from app.config import Settings, build_calendar, get_settings
from app.db.clinic import PostgresClinicRepository
from app.db.dashboard import CachedDashboard, PostgresDashboard
from app.db.migrations import apply_migrations
from app.db.pool import build_checkpointer, open_pool
from app.rag.factory import build_knowledge_base
from app.integrations.google.calendar import GoogleCalendarClient
from app.integrations.google.oauth import GoogleOAuth
from app.whatsapp.client import UazapiClient
from app.whatsapp.inbox import Inbox

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("app")


def _build_inbox(
    settings: Settings,
    calendar: GoogleCalendarClient | None,
    uazapi: UazapiClient,
    *,
    checkpointer,
    clinic: PostgresClinicRepository | None,
    prune,
    pool: AsyncConnectionPool | None = None,
) -> Inbox:
    prompt = PromptFile.load(settings.prompt_file)
    logger.info("Prompt %s: modelo=%s effort=%s", prompt.name, prompt.model, prompt.effort)
    model = build_chat_model(model=prompt.model, effort=prompt.effort, max_tokens=prompt.max_tokens)

    tools = (
        build_scheduling_tools(calendar, clinic=clinic, event_location=settings.calendar_event_location)
        if calendar
        else []
    )
    if calendar is None:
        logger.warning("GOOGLE_OAUTH_* não configurado: bot rodando sem tools de agendamento")
    elif not calendar.connected:
        logger.warning("Agenda Google não conectada: acesse /oauth/google/start para autorizar")
    else:
        logger.info("Agenda Google conectada: %d tools de agendamento", len(tools))

    knowledge = None
    if pool is not None and settings.openai_api_key:
        knowledge = build_knowledge_base(pool, openai_api_key=settings.openai_api_key, model=prompt.model)
        logger.info("Base de conhecimento ligada: RAG por especialidade")
    else:
        logger.warning("RAG desligado: precisa de DATABASE_URL e OPENAI_API_KEY")

    graph = build_graph(
        model,
        uazapi,
        prompt=prompt,
        tools=tools,
        # As tools só entram quando a agenda estiver conectada (pode acontecer com o app no ar).
        scheduling_available=lambda: calendar is not None and calendar.connected,
        history_limit=settings.history_limit,
        checkpointer=checkpointer,
        clinic=clinic,
        knowledge=knowledge,
    )
    return Inbox(graph, uazapi, debounce_seconds=settings.debounce_seconds, prune=prune)


def create_app(
    settings: Settings | None = None,
    inbox: Inbox | None = None,
    *,
    calendar: GoogleCalendarClient | None = None,
    oauth: GoogleOAuth | None = None,
    dashboard: CachedDashboard | None = None,
) -> FastAPI:
    """Os parâmetros permitem injetar dependências nos testes; em produção, tudo vem do ambiente."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        current = settings or get_settings()
        owned: list = []  # recursos criados aqui e fechados no desligamento
        if observability.enabled():
            logger.info("Langfuse ligado: traces em %s", os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST"))
        else:
            logger.warning("LANGFUSE_* não configurado: rodando sem observabilidade")

        agenda = calendar
        if agenda is None and current.google_configured:
            agenda = build_calendar(current)
            owned.append(agenda)
        google_oauth = oauth
        if google_oauth is None and current.google_configured:
            google_oauth = GoogleOAuth(client_id=current.google_client_id, client_secret=current.google_client_secret)
            owned.append(google_oauth)

        pool = None
        try:
            checkpointer, clinic, prune = InMemorySaver(), None, None
            app.state.database = "disabled"
            app.state.dashboard = dashboard
            if current.database_url:
                try:
                    pool = await open_pool(current.database_url, open_timeout=current.database_open_timeout)
                    await apply_migrations(pool)
                    saver = await build_checkpointer(pool)
                except Exception as exc:
                    logger.error("Não foi possível conectar ao banco (DATABASE_URL): %s", exc)
                    raise
                checkpointer = saver
                clinic = PostgresClinicRepository(pool)
                prune = lambda chat_id: saver.aprune([chat_id], strategy="keep_latest")  # noqa: E731
                app.state.database = "connected"
                app.state.dashboard = dashboard or CachedDashboard(PostgresDashboard(pool))
                logger.info("Banco conectado: histórico e cadastro no Postgres")
            else:
                logger.warning("DATABASE_URL não configurado: histórico em memória e sem cadastro de pacientes")

            current_inbox = inbox
            if current_inbox is None:
                uazapi = UazapiClient(current.uazapi_base_url, current.uazapi_token)
                owned.append(uazapi)
                current_inbox = _build_inbox(
                    current, agenda, uazapi, checkpointer=checkpointer, clinic=clinic, prune=prune, pool=pool
                )

            app.state.settings = current
            app.state.calendar = agenda
            app.state.oauth = google_oauth
            app.state.inbox = current_inbox
        except BaseException:
            if pool is not None:
                await pool.close()
            for resource in owned:
                await resource.aclose()
            raise
        yield
        observability.flush()
        for resource in owned:
            await resource.aclose()
        if pool is not None:
            await pool.close()

    app = FastAPI(title="WhatsApp bot (UAZAPI + LangGraph + Claude)", lifespan=lifespan)

    @app.get("/health")
    async def health(request: Request) -> dict:
        agenda = request.app.state.calendar
        return {
            "status": "ok",
            "calendar_connected": bool(agenda and agenda.connected),
            "database": request.app.state.database,
        }

    app.include_router(webhook_routes.router)
    app.include_router(oauth_routes.router)
    app.include_router(dashboard_routes.router)
    return app


app = create_app()
