import json
from datetime import datetime, time, timedelta

from app.db.clinic import BookingRecord, PostgresClinicRepository
from app.db.dashboard import SLOTS_PER_DAY, PostgresDashboard, business_days
from app.scheduling.rules import TZ


def _slot(day, hour):
    return datetime.combine(day, time(hour), tzinfo=TZ)


def _booking(evento_id, inicio, **kw) -> BookingRecord:
    base = dict(
        chat_id="5511999990000@s.whatsapp.net",
        contact_name="Maria",
        nome_paciente="Júlia Mendes",
        convenio="Vitalis Saúde",
        email="julia@exemplo.com",
        especialidade="Dermatologia - Dra. Camila Torres",
        tipo_consulta="primeira consulta",
    )
    base.update(kw)
    return BookingRecord(evento_id=evento_id, inicio=inicio, fim=inicio + timedelta(hours=1), **base)


async def _scenario(pool):
    hoje = datetime.now(TZ).date()
    d1, d2 = business_days(hoje + timedelta(1), 10)[:2]
    repo = PostgresClinicRepository(pool)
    await repo.touch_contact("5511888880000@s.whatsapp.net", "Curioso")  # conversou e não marcou
    await repo.record_booking(_booking("e1", _slot(d1, 10)))
    await repo.record_booking(_booking("e2", _slot(d1, 15), nome_paciente="Pedro Alves", tipo_consulta="retorno",
                                       convenio="particular", especialidade="Cardiologia"))
    await repo.record_booking(_booking("e3", _slot(d2, 9), convenio="  porto claro saúde "))
    await repo.record_reschedule("e3", _slot(d2, 11), _slot(d2, 12))
    await repo.record_booking(_booking("e4", _slot(d2, 14)))
    await repo.record_cancellation("e4")
    return hoje, d1, d2


async def test_overview_counts_and_rates(db_pool):
    hoje, d1, d2 = await _scenario(db_pool)
    data = await PostgresDashboard(db_pool).snapshot(hoje)
    v = data["visao_geral"]
    in_7 = sum(1 for d in (d1, d2) if (d - hoje).days < 7)
    assert v["proximos_7_dias"] == {1: 2, 2: 3}[in_7]
    assert v["capacidade_7_dias"] == len(business_days(hoje, 7)) * SLOTS_PER_DAY
    assert v["contatos_30_dias"] == 2
    assert v["conversao_30_dias"] == 0.5


async def test_schedule_heatmap_and_next_days(db_pool):
    hoje, d1, d2 = await _scenario(db_pool)
    agenda = (await PostgresDashboard(db_pool).snapshot(hoje))["agenda"]
    cells = {(c["dia_semana"], c["hora"]): c for c in agenda["mapa_calor"]["celulas"]}
    assert len(cells) == 5 * SLOTS_PER_DAY
    assert cells[(d1.isoweekday(), 10)]["consultas"] == 1
    assert cells[(d2.isoweekday(), 11)]["consultas"] == 1  # remarcada: conta no horário novo
    assert cells[(d2.isoweekday(), 14)]["consultas"] == 0  # cancelada não ocupa
    by_day = {d["dia"]: d for d in agenda["proximos_dias"]}
    assert by_day[d1.isoformat()]["consultas"] == 2
    assert by_day[d1.isoformat()]["ocupacao"] == round(2 / SLOTS_PER_DAY, 4)


async def test_demand_groups_specialty_and_folds_insurers(db_pool):
    hoje, _, _ = await _scenario(db_pool)
    demanda = (await PostgresDashboard(db_pool).snapshot(hoje))["demanda"]
    esp = {e["especialidade"]: e for e in demanda["especialidades"]}
    assert esp["Dermatologia"]["agendadas"] == 2 and esp["Dermatologia"]["canceladas"] == 1
    assert esp["Cardiologia"]["retornos"] == 1
    assert set(demanda["convenios"]["series"]) == {"Vitalis Saúde", "Particular", "Porto claro saúde"}


def test_fold_insurers_merges_case_and_keeps_most_used_spelling():
    from datetime import date

    from app.db.dashboard import _fold_insurers

    m = date(2026, 11, 1)
    rows = [
        {"mes": m, "convenio": "MedPlus Empresarial", "consultas": 3},
        {"mes": m, "convenio": "medplus empresarial", "consultas": 1},
        {"mes": m, "convenio": "particular", "consultas": 2},
    ]
    folded = _fold_insurers(rows, [m])
    assert folded["series"] == ["MedPlus Empresarial", "Particular"]
    assert folded["meses"] == [{"mes": "2026-11-01", "MedPlus Empresarial": 4, "Particular": 2}]


async def test_bot_funnel_moves_and_lead_time(db_pool):
    hoje, _, _ = await _scenario(db_pool)
    at = (await PostgresDashboard(db_pool).snapshot(hoje))["atendimento"]
    today = next(d for d in at["movimentacoes"] if d["dia"] == hoje.isoformat())
    assert (today["marcacoes"], today["remarcacoes"], today["cancelamentos"]) == (4, 1, 1)
    assert [f["contatos"] for f in at["funil"]] == [2, 1, 1]
    assert sum(b["consultas"] for b in at["antecedencia"]) == 4


async def test_snapshot_has_no_personal_data(db_pool):
    hoje, _, _ = await _scenario(db_pool)
    dump = json.dumps(await PostgresDashboard(db_pool).snapshot(hoje), default=str, ensure_ascii=False)
    for secret in ("Júlia", "Pedro", "julia@exemplo.com", "5511999990000", "5511888880000", "Curioso", "Maria"):
        assert secret not in dump
