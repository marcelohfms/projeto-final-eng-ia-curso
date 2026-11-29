"""Caixa de entrada do WhatsApp: processa mensagens recebidas: deduplica, agrupa rajadas (debounce) e executa o grafo.

Debounce: cada mensagem entra no buffer da conversa e espera `debounce_seconds`.
Se outra mensagem do mesmo chat chegar nesse intervalo, só a mais recente segue;
quando a espera termina sem novidade, todo o buffer vira um único turno do usuário.
Mensagens que chegam enquanto o Claude ainda está respondendo entram no ciclo seguinte.
"""

import asyncio
import logging
from collections import OrderedDict, defaultdict
from collections.abc import Awaitable, Callable

from langchain_core.messages import AnyMessage, HumanMessage, ToolMessage

from app.observability import ERROR_TAG, mark, trace_turn
from app.whatsapp.payload import IncomingMessage

logger = logging.getLogger(__name__)

ERROR_FALLBACK = "Desculpe, tive um problema para responder agora. Pode tentar de novo em instantes?"


class Inbox:
    def __init__(
        self,
        graph,
        whatsapp,
        *,
        debounce_seconds: float = 1.0,
        dedup_size: int = 5000,
        prune: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._graph = graph
        # Chamado ao fim de cada turno, ainda sob o lock da conversa (ex.: manter só o checkpoint mais recente).
        self._prune = prune
        self._whatsapp = whatsapp
        self._debounce_seconds = debounce_seconds
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._dedup_size = dedup_size
        # Textos aguardando o fim do debounce, por chat.
        self._buffers: defaultdict[str, list[str]] = defaultdict(list)
        # Nome mais recente do contato, por chat (vai para o prompt).
        self._contact_names: dict[str, str] = {}
        # Incrementa a cada mensagem; quem acorda do debounce com geração antiga desiste.
        self._generation: defaultdict[str, int] = defaultdict(int)
        # Um lock por chat: no máximo uma execução do grafo por conversa ao mesmo tempo.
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

        chat_id = incoming.chat_id
        self._buffers[chat_id].append(incoming.text)
        if incoming.sender_name:
            self._contact_names[chat_id] = incoming.sender_name
        self._generation[chat_id] += 1
        my_generation = self._generation[chat_id]

        await asyncio.sleep(self._debounce_seconds)
        if self._generation[chat_id] != my_generation:
            return  # chegou mensagem mais nova; ela vai processar o buffer

        async with self._locks[chat_id]:
            texts = self._buffers.pop(chat_id, [])
            if not texts:
                return  # um ciclo anterior já levou estas mensagens
            if len(texts) > 1:
                logger.info("Agrupando %d mensagens de %s", len(texts), chat_id)
            await self._process(chat_id, "\n".join(texts), self._contact_names.get(chat_id, ""))

    async def _process(self, chat_id: str, text: str, contact_name: str) -> None:
        await self._set_presence(chat_id, "composing")
        try:
            await self._run_turn(chat_id, text, contact_name)
        finally:
            await self._prune_checkpoints(chat_id)

    async def _run_turn(self, chat_id: str, text: str, contact_name: str) -> None:
        # Um trace por turno no Langfuse (no-op sem LANGFUSE_*), agrupado por conversa (session_id = chat_id).
        with trace_turn(chat_id, text, contact_name=contact_name) as turn:
            try:
                result = await self._graph.ainvoke(
                    {
                        "chat_id": chat_id,
                        "contact_name": contact_name,
                        "messages": [HumanMessage(content=text)],
                        "reply": "",
                    },
                    # recursion_limit: teto de passos do grafo por turno (cada ida às tools gasta 2; contexto e RAG, até 3).
                    {"configurable": {"thread_id": chat_id}, "recursion_limit": 25, "callbacks": turn.callbacks},
                )
            except Exception:
                logger.exception("Falha ao processar mensagem de %s", chat_id)
                mark(ERROR_TAG)
                turn.output = ERROR_FALLBACK
                await self._send_error_fallback(chat_id)
                return

            if _tool_failed_this_turn(result.get("messages", [])):
                mark("erro_tool")
            turn.output = result.get("reply") or None
            if not result.get("reply"):
                mark("sem_resposta")
                # Nada foi enviado, então o "digitando…" não seria cancelado sozinho.
                await self._set_presence(chat_id, "paused")

    async def _prune_checkpoints(self, chat_id: str) -> None:
        if self._prune is None:
            return
        try:
            await self._prune(chat_id)
        except Exception:
            logger.warning("Não foi possível limpar os checkpoints de %s", chat_id, exc_info=True)

    async def _set_presence(self, chat_id: str, presence: str) -> None:
        try:
            await self._whatsapp.send_presence(chat_id, presence)
        except Exception:
            logger.warning("Não foi possível enviar presença '%s'", presence, exc_info=True)

    async def _send_error_fallback(self, chat_id: str) -> None:
        try:
            await self._whatsapp.send_text(chat_id, ERROR_FALLBACK)
        except Exception:
            logger.exception("Falha ao enviar mensagem de erro ao usuário")


def _tool_failed_this_turn(messages: list[AnyMessage]) -> bool:
    """Alguma tool deste turno (depois da última mensagem do usuário) terminou em erro?"""
    last_human = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=-1)
    return any(isinstance(m, ToolMessage) and m.status == "error" for m in messages[last_human + 1 :])
