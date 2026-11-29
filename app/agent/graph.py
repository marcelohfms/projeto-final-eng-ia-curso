"""Grafo LangGraph do atendimento, com RAG por especialidade e tools de agendamento.

    START -> load_context -> rotear_especialidade ─┬─ especialidade ─> buscar_documentos ─┐
                                                   └─ nenhuma ─────────────────────────────┴─> agent
    agent -> (pediu tool?) ── sim ──> tools -> agent
                       ├─ resposta final ──> send_reply -> END
                       └─ resposta vazia ──> END

Sem base de conhecimento (sem banco ou sem OPENAI_API_KEY), `load_context` vai direto ao `agent`.
O roteamento e a busca também rodam uma vez por turno, antes do `agent`: os trechos entram no
prompt do sistema, que precisa ficar igual em todas as chamadas do turno. Os trechos acompanham a
conversa até uma nova pergunta de especialidade trazer outros: se sumissem numa pergunta geral, o
modelo deixaria de ver a base das respostas que já deu (e chegou a desmenti-las nos testes).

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

import asyncio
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
from app.observability import mark
from app.rag.knowledge import KnowledgeBase
from app.rag.specialties import ESPECIALIDADES

logger = logging.getLogger(__name__)

THINKING_BLOCK_TYPES = {"thinking", "redacted_thinking"}
RAG_STEP_TIMEOUT = 25.0  # teto (s) para rotear e para buscar; estourou, o turno segue sem RAG
INTERRUPTED_TURN_NOTE = "[Registro interno: este turno foi interrompido e nenhuma resposta foi enviada ao paciente."


class MessageSender(Protocol):
    async def send_text(self, number: str, text: str) -> object: ...


class ChatState(MessagesState):
    chat_id: str
    contact_name: str
    known_patients: list[str]
    rota: str  # especialidade da pergunta DESTE turno, ou "" (decide se há busca)
    rota_consulta: str  # pergunta autossuficiente usada na busca (resolve "e quanto custa?")
    especialidade: str  # especialidade dos trechos em `rag_context`
    rag_context: list[dict]  # trechos da base de conhecimento (ficam até a próxima busca)
    rag_origem: str  # id da mensagem do paciente que gerou a busca; saiu da janela, o contexto sai junto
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


def _tool_summary(call: dict, results: dict[str, ToolMessage]) -> str:
    result = results.get(call.get("id", ""))
    outcome = f"«{result.text}»" if result is not None else "interrompida, sem resultado"
    return f"{call.get('name', 'ferramenta')} → {outcome}"


def repair_previous_turn(messages: list[AnyMessage]) -> list[AnyMessage]:
    """Atualizações de estado que consertam turnos anteriores que não chegaram a uma resposta final.

    Um turno completo termina numa resposta do modelo sem tool calls, e o fim do turno já tira o
    thinking. Se um turno morreu no loop de tools (deploy, queda do banco, limite de passos) ou a
    resposta final veio vazia, sobram pedidos de tool sem resposta final, às vezes com thinking:
    reenviá-los ao Claude daria 400 em todo turno seguinte.

    Cada um desses trechos, entre duas mensagens do usuário e antes da atual, vira texto no lugar:
    o pedido de tool (mesmo id) passa a ser uma nota com as tools executadas e seus resultados, e as
    ToolMessages saem. Assim a conversa volta a ser válida sem perder o registro do que já foi feito
    (ex.: uma consulta marcada). Thinking que sobrar em turnos completos também é removido.
    """
    human_indexes = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    updates: list[AnyMessage] = []
    for start, end in zip(human_indexes, human_indexes[1:]):
        segment = messages[start + 1 : end]
        last = segment[-1] if segment else None
        finished = isinstance(last, AIMessage) and not last.tool_calls
        used_tools = any(isinstance(m, ToolMessage) or getattr(m, "tool_calls", None) for m in segment)
        if not used_tools or finished:
            updates += [without_thinking(m) for m in segment if has_thinking(m)]
            continue
        results = {m.tool_call_id: m for m in segment if isinstance(m, ToolMessage)}
        for m in segment:
            if isinstance(m, ToolMessage):
                updates.append(RemoveMessage(id=m.id))
            elif isinstance(m, AIMessage) and m.tool_calls:
                calls = "; ".join(_tool_summary(c, results) for c in m.tool_calls)
                updates.append(AIMessage(content=f"{INTERRUPTED_TURN_NOTE} Ferramentas executadas: {calls}]", id=m.id))
            elif has_thinking(m):
                updates.append(without_thinking(m))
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
    knowledge: KnowledgeBase | None = None,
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
                mark("falha_banco")
                patients = []
        repairs = repair_previous_turn(state["messages"])
        if any(isinstance(m, AIMessage) and m.text.startswith(INTERRUPTED_TURN_NOTE) for m in repairs):
            logger.warning("Turno anterior incompleto convertido em registro em %s", state["chat_id"])
            mark("turno_anterior_interrompido")
        update = {
            "known_patients": patients,
            "contact_name": contact_name,
            "messages": repairs,
            "rota": "",
            "rota_consulta": "",
        }
        origem = state.get("rag_origem")
        if origem and not any(m.id == origem for m in state["messages"]):
            # A pergunta que trouxe os trechos já saiu do histórico: não faz sentido mantê-los no prompt.
            update.update({"rag_context": [], "especialidade": "", "rag_origem": ""})
        return update

    async def rotear_especialidade(state: ChatState) -> dict:
        try:
            rota = await asyncio.wait_for(knowledge.route(state["messages"]), RAG_STEP_TIMEOUT)
        except Exception:
            logger.exception("Falha ao rotear a pergunta de %s", state["chat_id"])
            mark("falha_rag")
            return {"rota": ""}
        return {"rota": rota.especialidade or "", "rota_consulta": rota.consulta}

    def depois_do_roteamento(state: ChatState) -> str:
        return "buscar_documentos" if state.get("rota") else "agent"

    async def buscar_documentos(state: ChatState) -> dict:
        origem = next((m for m in reversed(state["messages"]) if isinstance(m, HumanMessage)), None)
        query = state.get("rota_consulta") or (origem.text if origem else "")
        try:
            trechos = await asyncio.wait_for(knowledge.lookup(query, state["rota"]), RAG_STEP_TIMEOUT)
        except Exception:
            logger.exception("Falha na busca da base de conhecimento (%s)", state["rota"])
            mark("falha_rag")
            return {}  # mantém os trechos anteriores, se houver
        return {"especialidade": state["rota"], "rag_context": trechos, "rag_origem": origem.id if origem else ""}

    async def agent(state: ChatState) -> dict:
        use_tools = bool(tools) and available()
        variables: dict = {"today": today_pt_br(), "scheduling_enabled": use_tools}
        if state.get("contact_name"):
            variables["contact_name"] = state["contact_name"]
        if state.get("known_patients"):
            variables["known_patients"] = state["known_patients"]
        if state.get("rag_context"):
            variables["rag_context"] = state["rag_context"]
            variables["rag_especialidade"] = ESPECIALIDADES.get(state["especialidade"], state["especialidade"])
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
        .add_edge("send_reply", END)
    )
    if knowledge is not None:
        builder.add_node("rotear_especialidade", rotear_especialidade)
        builder.add_node("buscar_documentos", buscar_documentos)
        builder.add_edge("load_context", "rotear_especialidade")
        builder.add_conditional_edges("rotear_especialidade", depois_do_roteamento, ["buscar_documentos", "agent"])
        builder.add_edge("buscar_documentos", "agent")
    else:
        builder.add_edge("load_context", "agent")
    destinations = ["send_reply", END]
    if tools:
        # handle_tool_errors=True: falhas inesperadas (ex.: API do Google fora) voltam ao modelo
        # como texto, e ele explica ao paciente em vez de o turno inteiro quebrar.
        builder.add_node("tools", ToolNode(list(tools), handle_tool_errors=True))
        builder.add_edge("tools", "agent")
        destinations.append("tools")
    builder.add_conditional_edges("agent", route_after_agent, destinations)
    return builder.compile(checkpointer=checkpointer)
