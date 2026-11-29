"""Grafo LangGraph do atendimento: gera a resposta com o LLM e envia pelo WhatsApp.

    START -> generate_reply -> (tem resposta?) -> send_reply -> END
                                     └─ não ──────────────────> END

O histórico de cada conversa fica no checkpointer, com thread_id = chatid do WhatsApp.
"""

import operator
from typing import Annotated, Protocol

from anthropic.types import MessageParam
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict


class ReplyGenerator(Protocol):
    async def reply(self, messages: list[MessageParam]) -> str: ...


class MessageSender(Protocol):
    async def send_text(self, number: str, text: str) -> object: ...


class ChatState(TypedDict):
    chat_id: str
    # Reducer operator.add: cada execução acrescenta mensagens ao histórico salvo no checkpoint.
    messages: Annotated[list[MessageParam], operator.add]
    reply: str


def trim_history(messages: list[MessageParam], limit: int) -> list[MessageParam]:
    """Mantém as últimas `limit` mensagens, começando sempre por uma mensagem do usuário."""
    recent = messages[-limit:] if limit > 0 else list(messages)
    while recent and recent[0]["role"] != "user":
        recent = recent[1:]
    return recent


def build_graph(
    llm: ReplyGenerator,
    sender: MessageSender,
    *,
    history_limit: int = 20,
    checkpointer: BaseCheckpointSaver | None = None,
):
    async def generate_reply(state: ChatState) -> dict:
        history = trim_history(state["messages"], history_limit)
        text = await llm.reply(history)
        update: dict = {"reply": text}
        if text:
            update["messages"] = [{"role": "assistant", "content": text}]
        return update

    async def send_reply(state: ChatState) -> dict:
        await sender.send_text(state["chat_id"], state["reply"])
        return {}

    def route_after_generate(state: ChatState) -> str:
        return "send_reply" if state.get("reply") else END

    return (
        StateGraph(ChatState)
        .add_node("generate_reply", generate_reply)
        .add_node("send_reply", send_reply)
        .add_edge(START, "generate_reply")
        .add_conditional_edges("generate_reply", route_after_generate, ["send_reply", END])
        .add_edge("send_reply", END)
        .compile(checkpointer=checkpointer)
    )
