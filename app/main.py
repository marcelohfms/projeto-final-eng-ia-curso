"""Servidor HTTP que recebe o webhook da UAZAPI.

Rodar: uv run uvicorn app.main:app --reload --port 8000
"""

import hmac
import logging
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from langgraph.checkpoint.memory import InMemorySaver

from app.bot import Bot
from app.config import Settings, get_settings
from app.graph import build_graph
from app.llm import build_chat_model
from app.uazapi import UazapiClient
from app.webhook import parse_incoming

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("app")


def create_app(settings: Settings | None = None, bot: Bot | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal settings, bot
        settings = settings or get_settings()
        uazapi = None
        if bot is None:
            uazapi = UazapiClient(settings.uazapi_base_url, settings.uazapi_token)
            model = build_chat_model(model=settings.anthropic_model, effort=settings.anthropic_effort)
            # InMemorySaver: histórico some ao reiniciar. Trocar por um checkpointer persistente depois.
            graph = build_graph(
                model,
                uazapi,
                system_prompt=settings.system_prompt,
                history_limit=settings.history_limit,
                checkpointer=InMemorySaver(),
            )
            bot = Bot(graph, uazapi, debounce_seconds=settings.debounce_seconds)
        app.state.settings = settings
        app.state.bot = bot
        yield
        if uazapi is not None:
            await uazapi.aclose()

    app = FastAPI(title="WhatsApp bot (UAZAPI + LangGraph + Claude)", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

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

    return app


app = create_app()
