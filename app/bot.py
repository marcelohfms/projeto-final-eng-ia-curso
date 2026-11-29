"""Processa uma mensagem recebida: deduplica, serializa por conversa e executa o grafo."""

import asyncio
import logging
from collections import OrderedDict, defaultdict

from app.webhook import IncomingMessage

logger = logging.getLogger(__name__)

ERROR_FALLBACK = "Desculpe, tive um problema para responder agora. Pode tentar de novo em instantes?"


class Bot:
    def __init__(self, graph, whatsapp, *, dedup_size: int = 5000) -> None:
        self._graph = graph
        self._whatsapp = whatsapp
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._dedup_size = dedup_size
        # Um lock por chat: mensagens seguidas da mesma pessoa são respondidas em ordem,
        # sem duas execuções concorrentes sobre o mesmo histórico.
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def _already_seen(self, message_id: str) -> bool:
        if not message_id:
            return False
        if message_id in self._seen:
            return True
        self._seen[message_id] = None
        if len(self._seen) > self._dedup_size:
            self._seen.popitem(last=False)
        return False

    async def handle(self, incoming: IncomingMessage) -> None:
        if self._already_seen(incoming.message_id):
            logger.info("Mensagem duplicada ignorada: %s", incoming.message_id)
            return

        async with self._locks[incoming.chat_id]:
            await self._show_typing(incoming.chat_id)
            try:
                await self._graph.ainvoke(
                    {
                        "chat_id": incoming.chat_id,
                        "messages": [{"role": "user", "content": incoming.text}],
                        "reply": "",
                    },
                    {"configurable": {"thread_id": incoming.chat_id}},
                )
            except Exception:
                logger.exception("Falha ao processar mensagem %s", incoming.message_id)
                await self._send_error_fallback(incoming.chat_id)

    async def _show_typing(self, chat_id: str) -> None:
        try:
            await self._whatsapp.send_presence(chat_id, "composing")
        except Exception:
            logger.warning("Não foi possível enviar presença 'digitando'", exc_info=True)

    async def _send_error_fallback(self, chat_id: str) -> None:
        try:
            await self._whatsapp.send_text(chat_id, ERROR_FALLBACK)
        except Exception:
            logger.exception("Falha ao enviar mensagem de erro ao usuário")
