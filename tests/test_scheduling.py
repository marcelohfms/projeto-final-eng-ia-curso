import asyncio
import random
from datetime import date, datetime, timedelta

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.google_calendar import GoogleCalendarClient
from app.graph import build_graph
from app.prompts import PromptFile
from app.scheduling import (
    CHAT_ID_PROPERTY,
    TZ,
    build_scheduling_tools,
    busy_intervals,
    day_slots,
    free_slots,
    is_valid_slot,
    pick_slots,
)

MONDAY = date(2026, 11, 30)  # segunda-feira
NOW = datetime(2026, 11, 30, 8, 0, tzinfo=TZ)


def at(day: date, hour: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=TZ)


def event(eid: str, start: datetime, *, chat_id: str | None = None, **extra) -> dict:
    body = {
        "id": eid,
        "status": "confirmed",
        "summary": f"Consulta {eid}",
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": (start + timedelta(hours=1)).isoformat()},
        **extra,
    }
    if chat_id:
        body["extendedProperties"] = {"private": {CHAT_ID_PROPERTY: chat_id}}
    return body


class FakeCalendar:
    def __init__(self, events: list[dict] | None = None):
        self.events = {e["id"]: e for e in events or []}
        self.sent_updates: list[tuple[str, str]] = []
        self._next = 0

    async def list_events(self, time_min, time_max, *, private_property=None):
        await asyncio.sleep(0)  # cede o loop, como uma chamada HTTP real
        result = []
        for e in self.events.values():
            start = datetime.fromisoformat(e["start"]["dateTime"])
            if not (time_min <= start < time_max):
                continue
            if private_property:
                key, value = private_property.split("=", 1)
                if (e.get("extendedProperties") or {}).get("private", {}).get(key) != value:
                    continue
            result.append(e)
        return sorted(result, key=lambda e: e["start"]["dateTime"])

    async def get_event(self, event_id):
        if event_id not in self.events:
            raise httpx.HTTPStatusError("404", request=httpx.Request("GET", "x"), response=httpx.Response(404))
        return self.events[event_id]

    async def create_event(self, body, *, send_updates):
        await asyncio.sleep(0)
        self._next += 1
        created = {**body, "id": f"ev{self._next}", "status": "confirmed"}
        self.events[created["id"]] = created
        self.sent_updates.append(("create", send_updates))
        return created

    async def patch_event(self, event_id, body, *, send_updates):
        self.events[event_id] = {**self.events[event_id], **body}
        self.sent_updates.append(("patch", send_updates))
        return self.events[event_id]

    async def delete_event(self, event_id, *, send_updates):
        del self.events[event_id]
        self.sent_updates.append(("delete", send_updates))


def tools_for(calendar, *, now=NOW, seed=0):
    tools = build_scheduling_tools(calendar, rng=random.Random(seed), clock=lambda: now)
    return {t.name: t for t in tools}


def offered(text: str) -> list[datetime]:
    return [datetime.fromisoformat(part.split(")")[0]).replace(tzinfo=TZ) for part in text.split("inicio=")[1:]]


# --- regras puras ---------------------------------------------------------------


def test_day_slots_business_hours_in_one_hour_blocks():
    assert [s.hour for s in day_slots(MONDAY)] == list(range(9, 18))
    assert day_slots(date(2026, 12, 5)) == []  # sábado
    assert day_slots(date(2026, 12, 6)) == []  # domingo


@pytest.mark.parametrize(
    ("slot", "valid"),
    [
        (at(MONDAY, 9), True),
        (at(MONDAY, 17), True),
        (at(MONDAY, 18), False),
        (at(MONDAY, 8), False),
        (at(MONDAY, 10).replace(minute=30), False),
        (at(date(2026, 12, 5), 10), False),
    ],
)
def test_is_valid_slot(slot, valid):
    assert is_valid_slot(slot) is valid


def test_free_slots_respects_busy_and_lead_time():
    now = at(MONDAY, 9).replace(minute=30)
    busy = busy_intervals([event("a", at(MONDAY, 12))])
    hours = [s.hour for s in free_slots([MONDAY], busy, now)]
    assert hours == [11, 13, 14, 15, 16, 17]  # 10h fica a menos de 1h de agora; 12h ocupado


def test_busy_intervals_ignores_free_cancelled_and_self():
    events = [
        event("free", at(MONDAY, 9), transparency="transparent"),
        event("cancelled", at(MONDAY, 10), status="cancelled"),
        event("self", at(MONDAY, 11)),
        event("busy", at(MONDAY, 12)),
    ]
    assert busy_intervals(events, ignore_event_id="self") == [(at(MONDAY, 12), at(MONDAY, 13))]


def test_pick_slots_with_shift():
    free = day_slots(MONDAY)
    rng = random.Random(1)
    assert all(s.hour < 12 for s in pick_slots(free, "manha", rng))
    assert len(pick_slots(free, "manha", rng)) == 3
    assert all(s.hour >= 12 for s in pick_slots(free, "tarde", rng))
    assert len(pick_slots(free, "tarde", rng)) == 3


def test_pick_slots_without_preference_splits_2_1_or_1_2():
    free = day_slots(MONDAY)
    splits = set()
    for seed in range(50):
        chosen = pick_slots(free, None, random.Random(seed))
        assert len(chosen) == 3 and chosen == sorted(chosen)
        splits.add(sum(s.hour < 12 for s in chosen))
    assert splits == {1, 2}  # 1 ou 2 de manhã; as duas combinações aparecem


def test_pick_slots_fills_from_other_shift_when_one_is_short():
    free = [at(MONDAY, 9)] + [at(MONDAY, h) for h in range(12, 18)]  # só 1 horário de manhã
    for seed in range(20):
        chosen = pick_slots(free, None, random.Random(seed))
        assert len(chosen) == 3
        assert sum(s.hour < 12 for s in chosen) == 1


def test_pick_slots_returns_less_when_not_enough():
    assert pick_slots([at(MONDAY, 10)], "manha", random.Random(0)) == [at(MONDAY, 10)]
    assert pick_slots([at(MONDAY, 10)], "tarde", random.Random(0)) == []


# --- tools ----------------------------------------------------------------------


async def test_buscar_horarios_specific_day_and_shift():
    calendar = FakeCalendar([event("x", at(date(2026, 12, 1), 10))])
    result = await tools_for(calendar)["buscar_horarios"].ainvoke({"turno": "manha", "data": "2026-12-01"})
    assert [s.hour for s in offered(result)] == [9, 11]  # só sobraram dois de manhã


async def test_buscar_horarios_without_date_uses_next_business_days():
    result = await tools_for(FakeCalendar())["buscar_horarios"].ainvoke({})
    slots = offered(result)
    assert len(slots) == 3
    assert all(s.weekday() < 5 and s.date() >= MONDAY for s in slots)
    assert sum(s.hour < 12 for s in slots) in (1, 2)


async def test_buscar_horarios_rejects_weekend_and_past():
    tools = tools_for(FakeCalendar())
    assert "segunda a sexta" in await tools["buscar_horarios"].ainvoke({"data": "2026-12-05"})
    assert "já passou" in await tools["buscar_horarios"].ainvoke({"data": "2026-11-27"})


async def test_agendar_creates_event_owned_by_chat():
    calendar = FakeCalendar()
    result = await tools_for(calendar)["agendar_consulta"].ainvoke(
        {
            "inicio": "2026-12-01T10:00",
            "nome_paciente": "Júlia Mendes",
            "especialidade": "Dermatologia - Dra. Camila Torres",
            "convenio": "particular",
            "tipo_consulta": "primeira consulta",
            "email": "julia@example.com",
            "chat_id": "5511999990000@s.whatsapp.net",
        }
    )
    assert "agendada" in result and "id=ev1" in result
    created = calendar.events["ev1"]
    assert created["start"]["dateTime"] == "2026-12-01T10:00:00-03:00"
    assert created["end"]["dateTime"] == "2026-12-01T11:00:00-03:00"
    assert created["extendedProperties"]["private"][CHAT_ID_PROPERTY] == "5511999990000@s.whatsapp.net"
    assert created["attendees"] == [{"email": "julia@example.com"}]
    assert "WhatsApp: 5511999990000" in created["description"]
    assert calendar.sent_updates == [("create", "all")]


async def test_agendar_rejects_busy_invalid_and_past_slots():
    calendar = FakeCalendar([event("x", at(date(2026, 12, 1), 10))])
    agendar = tools_for(calendar)["agendar_consulta"]
    base = {"nome_paciente": "A B", "especialidade": "Clínica geral", "convenio": "particular",
            "tipo_consulta": "retorno", "chat_id": "c1"}  # fmt: skip
    assert "ocupado" in await agendar.ainvoke({**base, "inicio": "2026-12-01T10:00"})
    assert "fora do atendimento" in await agendar.ainvoke({**base, "inicio": "2026-12-01T18:00"})
    assert "fora do atendimento" in await agendar.ainvoke({**base, "inicio": "2026-12-05T10:00"})
    assert "passou" in await agendar.ainvoke({**base, "inicio": "2026-11-27T10:00"})
    assert "inválido" in await agendar.ainvoke({**base, "inicio": "amanhã às 10"})
    assert len(calendar.events) == 1


async def test_agendar_same_slot_concurrently_books_only_once():
    calendar = FakeCalendar()
    agendar = tools_for(calendar)["agendar_consulta"]
    base = {"inicio": "2026-12-01T10:00", "nome_paciente": "A B", "especialidade": "Clínica geral",
            "convenio": "particular", "tipo_consulta": "retorno"}  # fmt: skip
    results = await asyncio.gather(
        agendar.ainvoke({**base, "chat_id": "c1"}), agendar.ainvoke({**base, "chat_id": "c2"})
    )
    assert sum("agendada" in r for r in results) == 1
    assert len(calendar.events) == 1


async def test_consultar_lists_only_own_events():
    calendar = FakeCalendar(
        [event("mine", at(date(2026, 12, 2), 9), chat_id="c1"), event("other", at(date(2026, 12, 2), 10), chat_id="c2")]
    )
    result = await tools_for(calendar)["consultar_agendamentos"].ainvoke({"chat_id": "c1"})
    assert "id=mine" in result and "other" not in result


async def test_reagendar_own_event_and_refuse_others():
    calendar = FakeCalendar([event("mine", at(date(2026, 12, 2), 9), chat_id="c1")])
    reagendar = tools_for(calendar)["reagendar_consulta"]
    refused = await reagendar.ainvoke({"evento_id": "mine", "novo_inicio": "2026-12-03T15:00", "chat_id": "c2"})
    assert "não encontrada" in refused
    done = await reagendar.ainvoke({"evento_id": "mine", "novo_inicio": "2026-12-03T15:00", "chat_id": "c1"})
    assert "remarcada" in done
    assert calendar.events["mine"]["start"]["dateTime"] == "2026-12-03T15:00:00-03:00"
    assert calendar.sent_updates == [("patch", "all")]


async def test_reagendar_to_same_slot_ignores_itself():
    calendar = FakeCalendar([event("mine", at(date(2026, 12, 2), 9), chat_id="c1")])
    result = await tools_for(calendar)["reagendar_consulta"].ainvoke(
        {"evento_id": "mine", "novo_inicio": "2026-12-02T09:00", "chat_id": "c1"}
    )
    assert "remarcada" in result


async def test_cancelar_own_event_and_refuse_others():
    calendar = FakeCalendar([event("mine", at(date(2026, 12, 2), 9), chat_id="c1")])
    cancelar = tools_for(calendar)["cancelar_consulta"]
    assert "não encontrada" in await cancelar.ainvoke({"evento_id": "mine", "chat_id": "c2"})
    assert "não encontrada" in await cancelar.ainvoke({"evento_id": "inexistente", "chat_id": "c1"})
    assert "cancelada" in await cancelar.ainvoke({"evento_id": "mine", "chat_id": "c1"})
    assert calendar.events == {}


def test_injected_chat_id_is_hidden_from_model():
    for t in tools_for(FakeCalendar()).values():
        assert "chat_id" not in t.tool_call_schema.model_json_schema().get("properties", {})


# --- loop de tools no grafo ----------------------------------------------------------

PROMPT = PromptFile.from_source(
    '---\nmodel: anthropic/claude-haiku-5-5\n---\n{{role "system"}}\nagenda={{scheduling_enabled}}\n'
)


class ScriptedModel:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.bound_tools = None

    def bind_tools(self, tools):
        self.bound_tools = [t.name for t in tools]
        return self

    async def ainvoke(self, messages, **kwargs):
        self.calls.append(list(messages))
        return self.responses.pop(0)


class FakeSender:
    def __init__(self):
        self.sent = []

    async def send_text(self, number, text):
        self.sent.append((number, text))


async def test_graph_runs_tool_loop_with_injected_chat_id_and_strips_thinking():
    thinking = {"type": "thinking", "thinking": "", "signature": "sig"}
    tool_call = AIMessage(
        content=[thinking, {"type": "tool_use", "id": "call1", "name": "agendar_consulta", "input": {}}],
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
    model, calendar, sender = ScriptedModel([tool_call, final]), FakeCalendar(), FakeSender()
    graph = build_graph(
        model, sender, prompt=PROMPT, tools=list(tools_for(calendar).values()), checkpointer=InMemorySaver()
    )
    config = {"configurable": {"thread_id": "c1"}}
    await graph.ainvoke({"chat_id": "c1", "messages": [HumanMessage("quero marcar")], "reply": ""}, config)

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
    model, sender = ScriptedModel([call, final]), FakeSender()
    graph = build_graph(model, sender, prompt=PROMPT, tools=list(tools_for(BrokenCalendar()).values()),
                        checkpointer=InMemorySaver())  # fmt: skip
    await graph.ainvoke(
        {"chat_id": "c1", "messages": [HumanMessage("horários?")], "reply": ""}, {"configurable": {"thread_id": "c1"}}
    )
    tool_result = model.calls[1][-1]
    assert isinstance(tool_result, ToolMessage) and "Google fora do ar" in tool_result.content
    assert sender.sent == [("c1", "A agenda está com problema, vou chamar a equipe.")]


async def test_clinic_prompt_switches_on_scheduling_flag():
    from app.prompts import DEFAULT_PROMPT_FILE

    prompt = PromptFile.load(DEFAULT_PROMPT_FILE)
    on = (await prompt.render({"today": "hoje", "scheduling_enabled": True}))[0].content
    off = (await prompt.render({"today": "hoje", "scheduling_enabled": False}))[0].content
    assert "buscar_horarios" in on and "não tem acesso à agenda" not in on
    assert "buscar_horarios" not in off and "não tem acesso à agenda" in off


# --- cliente HTTP do Google ---------------------------------------------------------------


async def test_google_client_refreshes_token_paginates_and_quotes_ids():
    requests: list[httpx.Request] = []
    pages = iter([{"items": [{"id": "1"}], "nextPageToken": "p2"}, {"items": [{"id": "2"}]}])

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        return httpx.Response(200, json=next(pages))

    client = GoogleCalendarClient(
        client_id="id", client_secret="secret", refresh_token="refresh", calendar_id="clinica@group.calendar.google.com",
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )  # fmt: skip
    events = await client.list_events(NOW, NOW + timedelta(days=1), private_property="whatsapp_chat_id=c1")

    assert [e["id"] for e in events] == ["1", "2"]
    token_request, first_page, second_page = requests
    assert b"grant_type=refresh_token" in token_request.content
    assert first_page.url.raw_path.split(b"?")[0] == b"/calendar/v3/calendars/clinica%40group.calendar.google.com/events"
    assert first_page.headers["Authorization"] == "Bearer tok"
    assert first_page.url.params["privateExtendedProperty"] == "whatsapp_chat_id=c1"
    assert first_page.url.params["singleEvents"] == "true"
    assert second_page.url.params["pageToken"] == "p2"


async def test_google_client_retries_once_on_401():
    calls = {"token": 0, "api": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            calls["token"] += 1
            return httpx.Response(200, json={"access_token": f"tok{calls['token']}", "expires_in": 3600})
        calls["api"] += 1
        if request.headers["Authorization"] == "Bearer tok1":
            return httpx.Response(401)
        return httpx.Response(200, json={"id": "ev"})

    client = GoogleCalendarClient(client_id="i", client_secret="s", refresh_token="r",
                                  http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))  # fmt: skip
    assert (await client.get_event("ev"))["id"] == "ev"
    assert calls == {"token": 2, "api": 2}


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
    graph = build_graph(model, FakeSender(), prompt=PROMPT, tools=list(tools_for(FakeCalendar()).values()),
                        scheduling_available=lambda: connected["value"], checkpointer=InMemorySaver())  # fmt: skip
    cfg = {"configurable": {"thread_id": "c1"}}
    await graph.ainvoke({"chat_id": "c1", "messages": [HumanMessage("oi")], "reply": ""}, cfg)
    assert model.calls[0][0].content == "agenda=false"
    connected["value"] = True
    await graph.ainvoke({"chat_id": "c1", "messages": [HumanMessage("oi")], "reply": ""}, cfg)
    assert model.calls[1][0].content == "agenda=true"
