"""POST /webhook: recebe os eventos da UAZAPI e entrega as mensagens à caixa de entrada."""

import hmac
import logging

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request

from app.config import Settings
from app.whatsapp.payload import parse_incoming

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/webhook")
async def webhook(request: Request, background: BackgroundTasks) -> dict:
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="JSON inválido")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Payload inválido")

    settings: Settings = request.app.state.settings
    # O payload traz o token da instância: aceitamos apenas eventos da nossa instância.
    if not hmac.compare_digest(str(payload.get("token", "")), settings.uazapi_token):
        raise HTTPException(status_code=403, detail="Token não reconhecido")

    incoming = parse_incoming(payload, reply_to_groups=settings.reply_to_groups)
    if incoming is None:
        return {"status": "ignored"}

    logger.info("Mensagem recebida de %s (%s)", incoming.chat_id, incoming.message_id)
    # A UAZAPI pede 200 imediato: o LLM e o envio rodam depois da resposta HTTP.
    background.add_task(request.app.state.inbox.handle, incoming)
    return {"status": "accepted"}
