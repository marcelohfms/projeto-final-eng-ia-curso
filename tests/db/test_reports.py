from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.db.clinic import PostgresClinicRepository
from app.scheduling.rules import TZ
from tests.db.test_clinic_repository import CHAT, booking, fetch

VIEWS = [
    "relatorio_consultas",
    "relatorio_consultas_por_dia",
    "relatorio_movimentacoes_por_dia",
    "relatorio_pacientes",
    "relatorio_contatos",
]


async def test_reports_reflect_booking_reschedule_and_cancel(db_pool):
    repo = PostgresClinicRepository(db_pool)
    d1 = datetime(2026, 12, 1, 10, 0, tzinfo=TZ)
    d3 = datetime(2026, 12, 3, 9, 0, tzinfo=TZ)
    pedro_inicio = datetime(2026, 12, 1, 15, 0, tzinfo=TZ)
    await repo.record_booking(booking(evento_id="j1", inicio=d1, fim=d1 + timedelta(minutes=30)))
    novo = d1 + timedelta(days=1)
    await repo.record_reschedule("j1", novo, novo + timedelta(minutes=30))
    await repo.record_booking(booking(evento_id="j2", inicio=d3, fim=d3 + timedelta(minutes=30)))
    await repo.record_cancellation("j2")
    await repo.record_booking(
        booking(
            evento_id="p1",
            nome_paciente="Pedro Alves",
            inicio=pedro_inicio,
            fim=pedro_inicio + timedelta(minutes=30),
        )
    )

    consultas = {
        r["evento_id"]: r for r in await fetch(db_pool, "select * from clinica.relatorio_consultas")
    }
    assert consultas["p1"]["turno"] == "tarde"
    assert consultas["j1"]["turno"] == "manha"
    assert consultas["j1"]["primeira_pelo_bot"] is True
    assert consultas["j2"]["primeira_pelo_bot"] is False
    assert consultas["p1"]["primeira_pelo_bot"] is True
    assert consultas["j1"]["dia_semana"] == 3  # 2026-12-02 é quarta-feira

    por_dia = {
        (r["dia"].isoformat(), r["especialidade"]): r
        for r in await fetch(db_pool, "select * from clinica.relatorio_consultas_por_dia")
    }
    dia2 = por_dia[("2026-12-02", "Dermatologia")]
    assert (dia2["agendadas"], dia2["remarcadas"]) == (1, 1)
    assert por_dia[("2026-12-03", "Dermatologia")]["canceladas"] == 1

    hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    mov = await fetch(
        db_pool, "select * from clinica.relatorio_movimentacoes_por_dia where dia = %s", hoje
    )
    assert len(mov) == 1
    assert (mov[0]["marcacoes"], mov[0]["remarcacoes"], mov[0]["cancelamentos"]) == (3, 1, 1)

    pacientes = await fetch(db_pool, "select * from clinica.relatorio_pacientes")
    julia = next(p for p in pacientes if p["paciente"].startswith("Júlia"))
    assert (julia["total_consultas"], julia["cancelamentos"]) == (1, 1)

    contatos = await fetch(db_pool, "select * from clinica.relatorio_contatos")
    assert len(contatos) == 1
    assert (contatos[0]["pacientes"], contatos[0]["consultas_marcadas"]) == (2, 3)
    assert contatos[0]["telefone"] == CHAT.split("@")[0]


async def test_reports_are_security_invoker(db_pool):
    rows = await fetch(
        db_pool,
        "select c.relname, c.reloptions from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = 'clinica' and c.relname = any(%s)",
        VIEWS,
    )
    assert {r["relname"] for r in rows} == set(VIEWS)
    for r in rows:
        assert "security_invoker=true" in r["reloptions"]
