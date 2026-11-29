import asyncio
from datetime import date, datetime

from app.agent.tools.scheduling import CHAT_ID_PROPERTY
from app.scheduling.rules import (
    TZ,
)
from tests.fakes import (
    MONDAY,
    FakeCalendar,
    at,
    event,
    tools_for,
)


def offered(text: str) -> list[datetime]:
    return [datetime.fromisoformat(part.split(")")[0]).replace(tzinfo=TZ) for part in text.split("inicio=")[1:]]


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
