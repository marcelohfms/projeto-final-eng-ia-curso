from dataclasses import replace
from datetime import datetime, timedelta

from app.db.clinic import BookingRecord, PostgresClinicRepository
from app.scheduling.rules import TZ

CHAT = "5511999990000@s.whatsapp.net"
INICIO = datetime(2026, 12, 10, 9, 0, tzinfo=TZ)


def booking(**overrides) -> BookingRecord:
    base = BookingRecord(
        chat_id=CHAT,
        contact_name="Maria",
        nome_paciente="Júlia Mendes",
        convenio="Vitalis Saúde",
        email="j@x.com",
        evento_id="ev-1",
        especialidade="Dermatologia",
        tipo_consulta="primeira consulta",
        inicio=INICIO,
        fim=INICIO + timedelta(minutes=30),
    )
    return replace(base, **overrides)


async def fetch(pool, sql, *args):
    async with pool.connection() as conn:
        cur = await conn.execute(sql, args)
        return await cur.fetchall()


async def test_booking_creates_contact_patient_and_appointment(db_pool):
    repo = PostgresClinicRepository(db_pool)
    await repo.record_booking(booking())
    assert await repo.known_patients(CHAT) == ["Júlia"]
    consultas = await fetch(db_pool, "select status from clinica.consultas")
    assert [c["status"] for c in consultas] == ["agendada"]
    eventos = await fetch(db_pool, "select tipo, inicio_novo from clinica.consulta_eventos")
    assert [(e["tipo"], e["inicio_novo"]) for e in eventos] == [("agendada", INICIO)]
    contatos = await fetch(db_pool, "select telefone from clinica.contatos")
    assert contatos[0]["telefone"] == "5511999990000"


async def test_same_name_written_differently_is_same_patient(db_pool):
    repo = PostgresClinicRepository(db_pool)
    await repo.record_booking(booking(nome_paciente="Júlia Mendes"))
    await repo.record_booking(booking(nome_paciente="JÚLIA  mendes", evento_id="ev-2"))
    pacientes = await fetch(db_pool, "select nome from clinica.pacientes")
    assert [p["nome"] for p in pacientes] == ["JÚLIA  mendes"]


async def test_booking_without_email_keeps_stored_email_and_updates_convenio(db_pool):
    repo = PostgresClinicRepository(db_pool)
    await repo.record_booking(booking(email="j@x.com", convenio="Vitalis Saúde"))
    await repo.record_booking(booking(email=None, convenio="particular", evento_id="ev-2"))
    detalhes = await repo.patient_details(CHAT, "Júlia Mendes")
    assert detalhes is not None
    assert detalhes.email == "j@x.com"
    assert detalhes.convenio == "particular"
    consultas = await fetch(db_pool, "select convenio from clinica.consultas order by criado_em")
    assert [c["convenio"] for c in consultas] == ["Vitalis Saúde", "particular"]


async def test_known_patients_disambiguates_shared_first_name(db_pool):
    repo = PostgresClinicRepository(db_pool)
    await repo.record_booking(booking(nome_paciente="Ana Souza", evento_id="e1"))
    await repo.record_booking(booking(nome_paciente="Ana Lima", evento_id="e2"))
    await repo.record_booking(booking(nome_paciente="Pedro Alves", evento_id="e3"))
    assert set(await repo.known_patients(CHAT)) == {"Ana Souza", "Ana Lima", "Pedro"}
    assert await repo.patient_details(CHAT, "Ana") is None
    pedro = await repo.patient_details(CHAT, "Pedro")
    assert pedro is not None and pedro.nome == "Pedro Alves"


async def test_unknown_contact_has_no_patients(db_pool):
    assert await PostgresClinicRepository(db_pool).known_patients(CHAT) == []


async def test_patient_details_never_crosses_contacts(db_pool):
    repo = PostgresClinicRepository(db_pool)
    await repo.record_booking(booking(chat_id="5511888880000@s.whatsapp.net"))
    assert await repo.patient_details(CHAT, "Júlia Mendes") is None
    assert await repo.patient_details(CHAT, "Júlia") is None


async def test_reschedule_and_cancel_history(db_pool):
    repo = PostgresClinicRepository(db_pool)
    await repo.record_booking(booking())
    novo = INICIO + timedelta(days=1)
    assert await repo.record_reschedule("ev-1", novo, novo + timedelta(minutes=30)) is True
    consulta = (await fetch(db_pool, "select reagendamentos, inicio from clinica.consultas"))[0]
    assert consulta["reagendamentos"] == 1 and consulta["inicio"] == novo
    eventos = await fetch(
        db_pool,
        "select tipo, inicio_anterior, inicio_novo from clinica.consulta_eventos"
        " where tipo = 'reagendada'",
    )
    assert [(e["inicio_anterior"], e["inicio_novo"]) for e in eventos] == [(INICIO, novo)]
    detalhes = await repo.patient_details(CHAT, "Júlia Mendes")
    assert detalhes is not None and detalhes.ultima_consulta == novo
    assert detalhes.ultima_especialidade == "Dermatologia"

    assert await repo.record_cancellation("ev-1") is True
    consulta = (await fetch(db_pool, "select status, cancelado_em from clinica.consultas"))[0]
    assert consulta["status"] == "cancelada" and consulta["cancelado_em"] is not None
    assert await repo.record_cancellation("ev-1") is False
    assert await repo.record_reschedule("ev-1", novo, novo) is False
    detalhes = await repo.patient_details(CHAT, "Júlia Mendes")
    assert detalhes is not None and detalhes.ultima_consulta is None


async def test_unknown_event_returns_false(db_pool):
    repo = PostgresClinicRepository(db_pool)
    assert await repo.record_reschedule("nao-existe", INICIO, INICIO) is False
    assert await repo.record_cancellation("nao-existe") is False


async def test_touch_contact_keeps_name_when_empty(db_pool):
    repo = PostgresClinicRepository(db_pool)
    await repo.touch_contact(CHAT, "Ana")
    await repo.touch_contact(CHAT, "")
    contatos = await fetch(db_pool, "select nome_whatsapp from clinica.contatos")
    assert [c["nome_whatsapp"] for c in contatos] == ["Ana"]
