import asyncio
from datetime import date, datetime, timedelta

from app.agent.tools.scheduling import CHAT_ID_PROPERTY
from app.scheduling.rules import (
    TZ,
    describe_slot,
)
from tests.fakes import (
    MONDAY,
    FakeCalendar,
    FakeClinicRepository,
    at,
    details,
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
            "contact_name": "Ana",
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
            "tipo_consulta": "retorno", "chat_id": "c1", "contact_name": "Ana"}  # fmt: skip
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
        agendar.ainvoke({**base, "chat_id": "c1", "contact_name": "Ana"}),
        agendar.ainvoke({**base, "chat_id": "c2", "contact_name": "Bia"}),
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


AGENDAR_ARGS = {
    "inicio": "2026-12-01T10:00",
    "nome_paciente": "Júlia Mendes",
    "especialidade": "Dermatologia - Dra. Camila Torres",
    "convenio": "particular",
    "tipo_consulta": "primeira consulta",
    "chat_id": "c1",
    "contact_name": "Ana",
}


async def test_agendar_records_booking_in_clinic():
    calendar, clinic = FakeCalendar(), FakeClinicRepository()
    await tools_for(calendar, clinic=clinic)["agendar_consulta"].ainvoke({**AGENDAR_ARGS, "email": " j@example.com "})
    [(name, (booking,))] = clinic.calls
    assert name == "record_booking"
    assert (booking.chat_id, booking.contact_name, booking.nome_paciente) == ("c1", "Ana", "Júlia Mendes")
    assert (booking.convenio, booking.email, booking.evento_id) == ("particular", "j@example.com", "ev1")
    assert (booking.especialidade, booking.tipo_consulta) == ("Dermatologia - Dra. Camila Torres", "primeira consulta")
    assert booking.inicio == at(date(2026, 12, 1), 10)
    assert booking.fim == booking.inicio + timedelta(hours=1)


async def test_db_failure_does_not_change_tool_results():
    async def run_all(clinic):
        calendar = FakeCalendar([event("mine", at(date(2026, 12, 2), 9), chat_id="c1")])
        tools = tools_for(calendar, clinic=clinic)
        return [
            await tools["agendar_consulta"].ainvoke(AGENDAR_ARGS),
            await tools["reagendar_consulta"].ainvoke(
                {"evento_id": "mine", "novo_inicio": "2026-12-03T15:00", "chat_id": "c1"}
            ),
            await tools["cancelar_consulta"].ainvoke({"evento_id": "mine", "chat_id": "c1"}),
        ]

    failing = FakeClinicRepository(error=RuntimeError("db fora"))
    assert await run_all(failing) == await run_all(None)
    assert [name for name, _ in failing.calls] == ["record_booking", "record_reschedule", "record_cancellation"]


async def test_db_failure_log_has_event_and_chat_ids(caplog):
    failing = FakeClinicRepository(error=RuntimeError("db fora"))
    calendar = FakeCalendar([event("mine", at(date(2026, 12, 2), 9), chat_id="c1")])
    tools = tools_for(calendar, clinic=failing)
    with caplog.at_level("ERROR"):
        await tools["agendar_consulta"].ainvoke(AGENDAR_ARGS)
        await tools["reagendar_consulta"].ainvoke(
            {"evento_id": "mine", "novo_inicio": "2026-12-03T15:00", "chat_id": "c1"}
        )
        await tools["cancelar_consulta"].ainvoke({"evento_id": "mine", "chat_id": "c1"})
    messages = [r.getMessage() for r in caplog.records if "Falha ao gravar" in r.getMessage()]
    assert len(messages) == 3
    assert all("chat_id=c1" in m for m in messages)
    assert "evento_id=ev1" in messages[0]
    assert all("evento_id=mine" in m for m in messages[1:])


async def test_reschedule_and_cancel_record_in_clinic():
    clinic = FakeClinicRepository()
    calendar = FakeCalendar([event("mine", at(date(2026, 12, 2), 9), chat_id="c1")])
    tools = tools_for(calendar, clinic=clinic)
    await tools["reagendar_consulta"].ainvoke({"evento_id": "mine", "novo_inicio": "2026-12-03T15:00", "chat_id": "c1"})
    await tools["cancelar_consulta"].ainvoke({"evento_id": "mine", "chat_id": "c1"})
    novo = at(date(2026, 12, 3), 15)
    assert clinic.calls == [
        ("record_reschedule", ("mine", novo, novo + timedelta(hours=1))),
        ("record_cancellation", ("mine",)),
    ]


async def test_reschedule_of_event_unknown_to_db_still_succeeds():
    clinic = FakeClinicRepository(reschedule_result=False, cancellation_result=False)
    calendar = FakeCalendar([event("mine", at(date(2026, 12, 2), 9), chat_id="c1")])
    tools = tools_for(calendar, clinic=clinic)
    result = await tools["reagendar_consulta"].ainvoke(
        {"evento_id": "mine", "novo_inicio": "2026-12-03T15:00", "chat_id": "c1"}
    )
    assert result == f"Consulta remarcada para {describe_slot(at(date(2026, 12, 3), 15))}."
    assert "cancelada" in await tools["cancelar_consulta"].ainvoke({"evento_id": "mine", "chat_id": "c1"})


NOT_FOUND = "Paciente não encontrado para este número; confirme o nome completo ou trate como paciente novo."


async def test_dados_paciente_found_ambiguous_and_other_contact():
    ultima = at(date(2026, 11, 20), 14)
    clinic = FakeClinicRepository(
        {
            "c1": [
                details("Pedro Alves", ultima_consulta=ultima),
                details("Ana Souza"),
                details("Ana Lima"),
            ],
            "c2": [details("Marcos Dias")],
        }
    )
    dados = tools_for(FakeCalendar(), clinic=clinic)["dados_paciente"]
    found = await dados.ainvoke({"nome": "Pedro", "chat_id": "c1"})
    assert found == (
        "Cadastro de Pedro Alves:\n- Convênio: Vitalis Saúde\n- E-mail: paciente@example.com\n"
        f"- Última consulta: Dermatologia em {describe_slot(ultima)}"
    )
    assert await dados.ainvoke({"nome": "Ana", "chat_id": "c1"}) == NOT_FOUND
    assert "Cadastro de Ana Lima:" in await dados.ainvoke({"nome": "Ana Lima", "chat_id": "c1"})
    assert await dados.ainvoke({"nome": "Marcos Dias", "chat_id": "c1"}) == NOT_FOUND


async def test_dados_paciente_missing_fields_and_db_error():
    clinic = FakeClinicRepository(
        {"c1": [details("Pedro Alves", convenio=None, email=None, ultima_especialidade=None)]}
    )
    dados = tools_for(FakeCalendar(), clinic=clinic)["dados_paciente"]
    assert await dados.ainvoke({"nome": "Pedro", "chat_id": "c1"}) == (
        "Cadastro de Pedro Alves:\n- Convênio: não informado\n- E-mail: não informado\n- Última consulta: nenhuma"
    )
    broken = tools_for(FakeCalendar(), clinic=FakeClinicRepository(error=RuntimeError("db fora")))["dados_paciente"]
    assert await broken.ainvoke({"nome": "Pedro", "chat_id": "c1"}) == (
        "Não consegui consultar o cadastro agora; pergunte os dados ao paciente."
    )


async def test_dados_paciente_only_offered_with_clinic():
    assert "dados_paciente" not in tools_for(FakeCalendar())
    assert "dados_paciente" in tools_for(FakeCalendar(), clinic=FakeClinicRepository())


def test_contact_name_is_hidden_from_model_schema():
    tools = tools_for(FakeCalendar(), clinic=FakeClinicRepository())
    for t in tools.values():
        props = t.tool_call_schema.model_json_schema().get("properties", {})
        assert "chat_id" not in props and "contact_name" not in props
