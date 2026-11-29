"""Grafo LangGraph do atendimento, com tools de agendamento.

    START -> load_context -> agent -> (pediu tool?) ── sim ──> tools -> agent
                       │
                       ├─ resposta final ──> send_reply -> END
                       └─ resposta vazia ──> END

O nó `load_context` roda uma vez por turno, antes do `agent`: registra o contato e carrega os
primeiros nomes dos pacientes que esse número já trouxe. Assim o prompt do sistema fica idêntico
em todas as chamadas do modelo dentro do turno (loop de tools), o que o thinking exige. Ele também
descarta o que sobrou de um turno anterior que morreu no meio do loop de tools.

O prompt (modelo, effort e mensagens iniciais) vem de um arquivo .prompt no formato Dotprompt,
renderizado a cada turno com a data de hoje, o nome do contato e se a agenda está disponível.

O histórico de cada conversa fica no checkpointer (thread_id = chatid do WhatsApp), no formato
MessagesState. Ao fim de cada turno:
- mensagens além de `history_limit` são apagadas com RemoveMessage;
- os blocos de thinking das mensagens do turno são removidos. Dentro do turno eles precisam
  voltar intactos ao Claude (loop de tools), mas no Haiku 5.5 reenviar thinking depois que o
  histórico anterior mudou (a janela deslizante) retorna 400.
"""

import logging
from collections.abc import Callable, Sequence
from typing import Protocol

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, RemoveMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from app.agent.llm import to_reply_message
from app.agent.prompts import PromptFile, today_pt_br
from app.db.clinic import ClinicRepository

logger = logging.getLogger(__name__)

THINKING_BLOCK_TYPES = {"thinking", "redacted_thinking"}


class MessageSender(Protocol):
    async def send_text(self, number: str, text: str) -> object: ...


class ChatState(MessagesState):
    chat_id: str
    contact_name: str
    known_patients: list[str]
    reply: str


def window_start(messages: list[AnyMessage], limit: int) -> int:
    """Índice onde começa a janela das últimas `limit` mensagens.

    Sempre começa numa mensagem do usuário e nunca depois da última delas, para que a
    conversa enviada ao modelo comece pelo usuário e não corte um ciclo de tool ao meio.
    """
    human_indexes = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    if not human_indexes:
        return 0
    start = max(0, len(messages) - limit) if limit > 0 else 0
    return next((i for i in human_indexes if i >= start), human_indexes[-1])


def has_thinking(message: AnyMessage) -> bool:
    return (
        isinstance(message, AIMessage)
        and isinstance(message.content, list)
        and any(
            isinstance(block, dict) and block.get("type") in THINKING_BLOCK_TYPES for block in message.content
        )
    )


def without_thinking(message: AIMessage) -> AIMessage:
    """Mesma mensagem (mesmo id, mesmas tool calls), sem os blocos de thinking."""
    content = [
        b for b in message.content if not (isinstance(b, dict) and b.get("type") in THINKING_BLOCK_TYPES)
    ]
    return message.model_copy(update={"content": content})


def repair_previous_turn(messages: list[AnyMessage]) -> list[AnyMessage]:
    """Atualizações de estado que consertam o turno anterior, se ele morreu no meio do loop de tools.

    Entre a penúltima e a última mensagem do usuário só pode haver o ciclo completo do turno
    anterior, terminado por uma resposta final do modelo. Se sobrou um pedido de tool (com thinking)
    sem resposta final, reenviá-lo ao Claude daria 400 em todo turno seguinte: o segmento é removido
    (as duas mensagens do usuário ficam; o langchain-anthropic as junta). Blocos de thinking que
    sobrarem em mensagens anteriores ao turno atual também são removidos.
    """
    human_indexes = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    if not human_indexes:
        return []
    current = human_indexes[-1]
    updates: list[AnyMessage] = []
    removed: set[int] = set()
    if len(human_indexes) > 1:
        segment = range(human_indexes[-2] + 1, current)
        used_tools = any(
            isinstance(messages[i], ToolMessage) or getattr(messages[i], "tool_calls", None) for i in segment
        )
        last = messages[segment[-1]] if segment else None
        finished = isinstance(last, AIMessage) and not last.tool_calls
        if used_tools and not finished:
            removed = set(segment)
            updates = [RemoveMessage(id=messages[i].id) for i in segment]
    updates += [without_thinking(m) for i, m in enumerate(messages[:current]) if i not in removed and has_thinking(m)]
    return updates


def build_graph(
    model: BaseChatModel,
    sender: MessageSender,
    *,
    prompt: PromptFile,
    tools: Sequence[BaseTool] = (),
    scheduling_available: Callable[[], bool] | None = None,
    history_limit: int = 20,
    checkpointer: BaseCheckpointSaver | None = None,
    clinic: ClinicRepository | None = None,
):
    """`scheduling_available` diz, a cada turno, se as tools podem ser usadas (ex.: agenda conectada)."""
    model_with_tools = model.bind_tools(list(tools)) if tools else model
    available = scheduling_available or (lambda: True)

    async def load_context(state: ChatState) -> dict:
        contact_name = state.get("contact_name", "")
        patients: list[str] = []
        if clinic is not None:
            try:
                await clinic.touch_contact(state["chat_id"], contact_name)
                patients = await clinic.known_patients(state["chat_id"])
            except Exception:
                logger.exception("Falha ao carregar o contexto do contato %s", state["chat_id"])
                patients = []
        repairs = repair_previous_turn(state["messages"])
        if any(isinstance(m, RemoveMessage) for m in repairs):
            logger.warning("Turno anterior incompleto descartado em %s", state["chat_id"])
        return {"known_patients": patients, "contact_name": contact_name, "messages": repairs}

    async def agent(state: ChatState) -> dict:
        use_tools = bool(tools) and available()
        variables: dict = {"today": today_pt_br(), "scheduling_enabled": use_tools}
        if state.get("contact_name"):
            variables["contact_name"] = state["contact_name"]
        if state.get("known_patients"):
            variables["known_patients"] = state["known_patients"]
        prompt_messages = await prompt.render(variables)

        # O histórico já chega podado ao fim de cada turno; não cortamos no meio do turno,
        # senão os blocos de thinking do loop de tools seriam reenviados com outro histórico.
        messages = state["messages"]
        llm = model_with_tools if use_tools else model
        response = await llm.ainvoke([*prompt_messages, *messages])

        if getattr(response, "tool_calls", None):
            return {"messages": [response]}

        reply = to_reply_message(response)
        new_messages = [reply] if reply.text else []
        everything = [*messages, *new_messages]
        cut = window_start(everything, history_limit)
        removals = [RemoveMessage(id=m.id) for m in messages[:cut]]
        cleaned = [without_thinking(m) for m in messages[cut:] if has_thinking(m)]
        return {"messages": [*removals, *cleaned, *new_messages], "reply": reply.text}

    async def send_reply(state: ChatState) -> dict:
        await sender.send_text(state["chat_id"], state["reply"])
        return {}

    def route_after_agent(state: ChatState) -> str:
        last = state["messages"][-1] if state["messages"] else None
        if isinstance(last, AIMessage) and last.tool_calls and tools:
            return "tools"
        return "send_reply" if state.get("reply") else END

    builder = (
        StateGraph(ChatState)
        .add_node("load_context", load_context)
        .add_node("agent", agent)
        .add_node("send_reply", send_reply)
        .add_edge(START, "load_context")
        .add_edge("load_context", "agent")
        .add_edge("send_reply", END)
    )
    destinations = ["send_reply", END]
    if tools:
        # handle_tool_errors=True: falhas inesperadas (ex.: API do Google fora) voltam ao modelo
        # como texto, e ele explica ao paciente em vez de o turno inteiro quebrar.
        builder.add_node("tools", ToolNode(list(tools), handle_tool_errors=True))
        builder.add_edge("tools", "agent")
        destinations.append("tools")
    builder.add_conditional_edges("agent", route_after_agent, destinations)
    return builder.compile(checkpointer=checkpointer)
