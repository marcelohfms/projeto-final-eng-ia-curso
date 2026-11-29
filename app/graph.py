"""Grafo LangGraph do atendimento: gera a resposta com o LLM e envia pelo WhatsApp.

    START -> generate_reply -> (tem resposta?) -> send_reply -> END
                                     └─ não ──────────────────> END

O histórico de cada conversa fica no checkpointer, com thread_id = chatid do WhatsApp.
O estado usa MessagesState (reducer add_messages); mensagens além de `history_limit`
são apagadas do checkpoint com RemoveMessage, então o histórico salvo não cresce sem limite.
"""

from typing import Protocol

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AnyMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
)
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, MessagesState, StateGraph

from app.llm import to_reply_message


class MessageSender(Protocol):
    async def send_text(self, number: str, text: str) -> object: ...


class ChatState(MessagesState):
    chat_id: str
    reply: str


def window_start(messages: list[AnyMessage], limit: int) -> int:
    """Índice onde começa a janela das últimas `limit` mensagens, sempre numa mensagem do usuário."""
    start = max(0, len(messages) - limit) if limit > 0 else 0
    while start < len(messages) and not isinstance(messages[start], HumanMessage):
        start += 1
    return start


def build_graph(
    model: BaseChatModel,
    sender: MessageSender,
    *,
    system_prompt: str,
    history_limit: int = 20,
    checkpointer: BaseCheckpointSaver | None = None,
):
    async def generate_reply(state: ChatState) -> dict:
        messages = state["messages"]
        history = messages[window_start(messages, history_limit) :]
        response = await model.ainvoke([SystemMessage(content=system_prompt), *history])
        reply = to_reply_message(response)

        new_messages = [reply] if reply.text else []
        # Poda o checkpoint para a mesma janela que o modelo vê na próxima rodada.
        cut = window_start([*messages, *new_messages], history_limit)
        removals = [RemoveMessage(id=m.id) for m in messages[:cut]]
        return {"messages": [*removals, *new_messages], "reply": reply.text}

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
