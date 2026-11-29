import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent.graph import INTERRUPTED_TURN_NOTE, build_graph, window_start
from app.agent.llm import REFUSAL_FALLBACK
from app.agent.prompts import PromptFile
from app.agent.tools.scheduling import CHAT_ID_PROPERTY
from tests.fakes import (
    SYSTEM,
    FakeCalendar,
    FakeClinicRepository,
    FakeModel,
    FakeWhatsApp,
    ScriptedModel,
    details,
    graph_for,
    run,
    simplify,
    tools_for,
)


def test_window_start_begins_on_human():
    msgs = [HumanMessage("1"), AIMessage("2"), HumanMessage("3")]
    assert window_start(msgs, 2) == 2
    assert window_start(msgs, 10) == 0


async def test_graph_keeps_history_per_chat():
    model, wa = FakeModel(["r1", "r2", "outra"]), FakeWhatsApp()
    graph = graph_for(model, wa)

    await run(graph, "a", "oi")
    await run(graph, "a", "tudo bem?")
    await run(graph, "b", "olá")

    assert simplify(model.calls[1]) == [
        ("system", SYSTEM),
        ("human", "oi"),
        ("ai", "r1"),
        ("human", "tudo bem?"),
    ]
    assert simplify(model.calls[2]) == [("system", SYSTEM), ("human", "olá")]
    assert wa.sent == [("a", "r1"), ("a", "r2"), ("b", "outra")]


async def test_graph_prunes_checkpoint_to_history_limit():
    model, wa = FakeModel(["r1", "r2", "r3"]), FakeWhatsApp()
    graph = graph_for(model, wa, history_limit=3)
    for text in ["m1", "m2", "m3"]:
        await run(graph, "a", text)

    state = await graph.aget_state({"configurable": {"thread_id": "a"}})
    assert simplify(state.values["messages"]) == [("human", "m3"), ("ai", "r3")]
    # O modelo nunca recebe mais que a janela, e ela sempre começa no usuário.
    assert simplify(model.calls[2]) == [
        ("system", SYSTEM),
        ("human", "m2"),
        ("ai", "r2"),
        ("human", "m3"),
    ]


async def test_graph_stores_only_text_without_thinking():
    response = AIMessage(
        content=[
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": " resposta "},
        ],
        response_metadata={"stop_reason": "end_turn"},
    )
    model, wa = FakeModel([response]), FakeWhatsApp()
    graph = graph_for(model, wa)
    await run(graph, "a", "oi")

    state = await graph.aget_state({"configurable": {"thread_id": "a"}})
    assert state.values["messages"][-1].content == "resposta"
    assert wa.sent == [("a", "resposta")]


async def test_graph_refusal_sends_fallback():
    refusal = AIMessage(content="", response_metadata={"stop_reason": "refusal"})
    wa = FakeWhatsApp()
    await run(graph_for(FakeModel([refusal]), wa), "a", "oi")
    assert wa.sent == [("a", REFUSAL_FALLBACK)]


async def test_graph_skips_send_on_empty_reply():
    wa = FakeWhatsApp()
    result = await run(graph_for(FakeModel([""]), wa), "a", "oi")
    assert wa.sent == []
    assert result["reply"] == ""


async def test_graph_with_langchain_chat_model():
    model = GenericFakeChatModel(messages=iter([AIMessage(content="via LangChain")]))
    wa = FakeWhatsApp()
    await run(graph_for(model, wa), "a", "oi")
    assert wa.sent == [("a", "via LangChain")]


PROMPT = PromptFile.from_source(
    '---\nmodel: anthropic/claude-haiku-5-5\n---\n{{role "system"}}\nagenda={{scheduling_enabled}}\n'
)


async def test_graph_runs_tool_loop_with_injected_chat_id_and_strips_thinking():
    thinking = {"type": "thinking", "thinking": "", "signature": "sig"}
    tool_call = AIMessage(
        content=[
            thinking,
            {
                "type": "tool_use",
                "id": "call1",
                "name": "agendar_consulta",
                "input": {},
            },
        ],
        tool_calls=[
            {
                "name": "agendar_consulta",
                "id": "call1",
                "args": {
                    "inicio": "2026-12-01T10:00",
                    "nome_paciente": "Júlia Mendes",
                    "especialidade": "Dermatologia",
                    "convenio": "particular",
                    "tipo_consulta": "primeira consulta",
                },
            }
        ],
    )
    final = AIMessage(content=[thinking, {"type": "text", "text": "Prontinho, agendado!"}],
                      response_metadata={"stop_reason": "end_turn"})  # fmt: skip
    model, calendar, sender = (
        ScriptedModel([tool_call, final]),
        FakeCalendar(),
        FakeWhatsApp(),
    )
    graph = build_graph(
        model,
        sender,
        prompt=PROMPT,
        tools=list(tools_for(calendar).values()),
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "c1"}}
    await graph.ainvoke(
        {"chat_id": "c1", "messages": [HumanMessage("quero marcar")], "reply": ""},
        config,
    )

    assert model.bound_tools and "buscar_horarios" in model.bound_tools
    assert model.calls[0][0].content == "agenda=true"
    # Dentro do turno, a mensagem com thinking volta intacta ao modelo junto com o resultado da tool.
    second_call = model.calls[1]
    assert second_call[-2].content[0]["type"] == "thinking"
    assert isinstance(second_call[-1], ToolMessage) and "agendada" in second_call[-1].content
    # A tool recebeu o chat_id do estado, não do modelo.
    assert calendar.events["ev1"]["extendedProperties"]["private"][CHAT_ID_PROPERTY] == "c1"
    assert sender.sent == [("c1", "Prontinho, agendado!")]
    # Ao fim do turno, nenhum bloco de thinking fica no histórico salvo.
    state = await graph.aget_state(config)
    for m in state.values["messages"]:
        if isinstance(m, AIMessage) and isinstance(m.content, list):
            assert all(b.get("type") != "thinking" for b in m.content)
    ai_with_calls = [m for m in state.values["messages"] if isinstance(m, AIMessage) and m.tool_calls]
    assert ai_with_calls and ai_with_calls[0].tool_calls[0]["id"] == "call1"


async def test_graph_tool_error_goes_back_to_model():
    class BrokenCalendar(FakeCalendar):
        async def list_events(self, *args, **kwargs):
            raise RuntimeError("Google fora do ar")

    call = AIMessage(content="", tool_calls=[{"name": "buscar_horarios", "id": "c", "args": {}}])
    final = AIMessage(content="A agenda está com problema, vou chamar a equipe.", response_metadata={})
    model, sender = ScriptedModel([call, final]), FakeWhatsApp()
    graph = build_graph(model, sender, prompt=PROMPT, tools=list(tools_for(BrokenCalendar()).values()),
                        checkpointer=InMemorySaver())  # fmt: skip
    await graph.ainvoke(
        {"chat_id": "c1", "messages": [HumanMessage("horários?")], "reply": ""},
        {"configurable": {"thread_id": "c1"}},
    )
    tool_result = model.calls[1][-1]
    assert isinstance(tool_result, ToolMessage) and "Google fora do ar" in tool_result.content
    assert sender.sent == [("c1", "A agenda está com problema, vou chamar a equipe.")]


async def test_graph_hides_tools_while_calendar_disconnected():
    connected = {"value": False}
    final = AIMessage(content="Sem agenda agora.", response_metadata={})

    class SpyModel(ScriptedModel):
        def bind_tools(self, tools):
            bound = ScriptedModel(self.responses)
            bound.calls = self.calls
            bound.tag = "with_tools"
            return bound

    model = SpyModel([final, AIMessage(content="Com agenda.", response_metadata={})])
    graph = build_graph(model, FakeWhatsApp(), prompt=PROMPT, tools=list(tools_for(FakeCalendar()).values()),
                        scheduling_available=lambda: connected["value"], checkpointer=InMemorySaver())  # fmt: skip
    cfg = {"configurable": {"thread_id": "c1"}}
    await graph.ainvoke({"chat_id": "c1", "messages": [HumanMessage("oi")], "reply": ""}, cfg)
    assert model.calls[0][0].content == "agenda=false"
    connected["value"] = True
    await graph.ainvoke({"chat_id": "c1", "messages": [HumanMessage("oi")], "reply": ""}, cfg)
    assert model.calls[1][0].content == "agenda=true"


def _tool_turn_model() -> ScriptedModel:
    call = AIMessage(content="", tool_calls=[{"name": "buscar_horarios", "id": "t1", "args": {}}])
    final = AIMessage(content="Pronto!", response_metadata={"stop_reason": "end_turn"})
    return ScriptedModel([call, final])


async def test_known_patients_go_to_system_prompt_once_per_turn():
    clinic = FakeClinicRepository({"a": [details("Ana Souza"), details("Júlia Mendes")]})
    model, wa = _tool_turn_model(), FakeWhatsApp()
    graph = graph_for(model, wa, clinic=clinic, tools=list(tools_for(FakeCalendar()).values()))

    await run(graph, "a", "oi")

    assert len(model.calls) == 2
    assert [c[0].content for c in model.calls] == [f"{SYSTEM} | pacientes: Ana;Júlia;"] * 2
    assert [c for c in clinic.calls if c[0] == "known_patients"] == [("known_patients", ("a",))]
    assert clinic.calls[0] == ("touch_contact", ("a", ""))


async def test_prompt_never_contains_patient_details():
    clinic = FakeClinicRepository({"a": [details("Ana Souza")]})
    model = FakeModel(["ok"])
    await run(graph_for(model, FakeWhatsApp(), clinic=clinic), "a", "oi")

    system = model.calls[0][0].content
    for secret in ("Vitalis", "paciente@example.com", "Dermatologia"):
        assert secret not in system


async def test_repository_failure_does_not_break_turn():
    clinic = FakeClinicRepository(error=RuntimeError("db fora"))
    model, wa = FakeModel(["ok"]), FakeWhatsApp()
    await run(graph_for(model, wa, clinic=clinic), "a", "oi")

    assert model.calls[0][0].content == SYSTEM
    assert wa.sent == [("a", "ok")]


THINKING = {"type": "thinking", "thinking": "", "signature": "sig"}


def _dead_tool_call(tool_id: str = "t1") -> AIMessage:
    return AIMessage(
        content=[THINKING, {"type": "tool_use", "id": tool_id, "name": "buscar_horarios", "input": {}}],
        tool_calls=[{"name": "buscar_horarios", "id": tool_id, "args": {}}],
    )


def _block_types(message) -> list[str]:
    return [] if isinstance(message.content, str) else [b.get("type") for b in message.content]


def _no_tool_traces(messages) -> bool:
    return not any(
        isinstance(m, ToolMessage) or getattr(m, "tool_calls", None) or "tool_use" in _block_types(m)
        or "thinking" in _block_types(m)
        for m in messages
    )


@pytest.mark.parametrize("with_tool_result", [False, True])
async def test_turn_that_died_in_tool_loop_becomes_a_note_on_next_turn(with_tool_result, caplog):
    model, wa = FakeModel(["Oi de novo!"]), FakeWhatsApp()
    graph = graph_for(model, wa)
    cfg = {"configurable": {"thread_id": "a"}}
    dead = [HumanMessage("oi"), _dead_tool_call()]
    if with_tool_result:
        dead.append(ToolMessage(content="horários", tool_call_id="t1"))
    await graph.aupdate_state(cfg, {"chat_id": "a", "messages": dead, "reply": ""})

    with caplog.at_level("WARNING"):
        await run(graph, "a", "alô?")

    sent = model.calls[0][1:]
    assert [type(m).__name__ for m in sent] == ["HumanMessage", "AIMessage", "HumanMessage"]
    assert sent[1].text.startswith(INTERRUPTED_TURN_NOTE)
    expected = "buscar_horarios → «horários»" if with_tool_result else "buscar_horarios → interrompida, sem resultado"
    assert expected in sent[1].text
    assert _no_tool_traces(sent)
    assert wa.sent == [("a", "Oi de novo!")]
    assert "Turno anterior incompleto convertido em registro em a" in caplog.text
    stored = (await graph.aget_state(cfg)).values["messages"]
    assert _no_tool_traces(stored)


async def test_two_dead_turns_in_a_row_are_both_repaired():
    """Turno N morreu no loop de tools e o N+1 morreu antes de salvar o reparo."""
    model = FakeModel(["ok"])
    graph = graph_for(model, FakeWhatsApp())
    cfg = {"configurable": {"thread_id": "a"}}
    dead = [HumanMessage("oi"), _dead_tool_call(), HumanMessage("alô?")]
    await graph.aupdate_state(cfg, {"chat_id": "a", "messages": dead, "reply": ""})

    await run(graph, "a", "tem alguém?")

    sent = model.calls[0][1:]
    assert [type(m).__name__ for m in sent] == ["HumanMessage", "AIMessage", "HumanMessage", "HumanMessage"]
    assert _no_tool_traces(sent)


async def test_tools_with_empty_final_reply_keep_the_record():
    """As tools rodaram (ex.: marcação) e a resposta final veio vazia: o resultado não pode sumir."""
    booked = "Consulta agendada para segunda (id=ev1)."
    stripped_call = AIMessage(
        content=[{"type": "tool_use", "id": "t1", "name": "agendar_consulta", "input": {}}],
        tool_calls=[{"name": "agendar_consulta", "id": "t1", "args": {}}],
    )
    model = FakeModel(["Sua consulta já está marcada."])
    graph = graph_for(model, FakeWhatsApp())
    cfg = {"configurable": {"thread_id": "a"}}
    state = [HumanMessage("marca pra mim"), stripped_call, ToolMessage(content=booked, tool_call_id="t1")]
    await graph.aupdate_state(cfg, {"chat_id": "a", "messages": state, "reply": ""})

    await run(graph, "a", "e aí, marcou?")

    sent = model.calls[0][1:]
    assert [type(m).__name__ for m in sent] == ["HumanMessage", "AIMessage", "HumanMessage"]
    assert f"agendar_consulta → «{booked}»" in sent[1].text
    assert _no_tool_traces(sent)


async def test_stray_thinking_in_older_messages_is_stripped_on_next_turn():
    model = FakeModel(["ok"])
    graph = graph_for(model, FakeWhatsApp())
    cfg = {"configurable": {"thread_id": "a"}}
    old = AIMessage(content=[THINKING, {"type": "text", "text": "resposta"}])
    await graph.aupdate_state(cfg, {"chat_id": "a", "messages": [HumanMessage("oi"), old], "reply": ""})

    await run(graph, "a", "e aí")

    assert [_block_types(m) for m in model.calls[0][1:] if isinstance(m, AIMessage)] == [["text"]]


async def test_completed_history_is_left_untouched(caplog):
    model, wa = ScriptedModel([_tool_turn_model().responses[0], AIMessage(content="Pronto!"), AIMessage(content="De nada")]), FakeWhatsApp()
    graph = graph_for(model, wa, tools=list(tools_for(FakeCalendar()).values()))
    await run(graph, "a", "oi")
    cfg = {"configurable": {"thread_id": "a"}}
    before = (await graph.aget_state(cfg)).values["messages"]

    with caplog.at_level("WARNING"):
        await run(graph, "a", "obrigado")

    sent = model.calls[-1][1:]
    assert [m.id for m in sent[: len(before)]] == [m.id for m in before]
    assert "incompleto" not in caplog.text
