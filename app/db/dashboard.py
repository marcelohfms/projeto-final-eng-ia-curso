"""Números agregados do painel de gestão (/painel).

Só contagens e taxas: nada aqui devolve nome, telefone, e-mail ou o convênio de uma pessoa,
porque a página é pública. Datas no fuso de São Paulo.
"""

import asyncio
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Protocol

from psycopg_pool import AsyncConnectionPool

from app.scheduling.rules import CLOSE_HOUR, OPEN_HOUR, TZ, is_business_day

SLOTS_PER_DAY = CLOSE_HOUR - OPEN_HOUR  # blocos de 1 hora por dia útil (agenda única da clínica)
HOURS = list(range(OPEN_HOUR, CLOSE_HOUR))
WEEKDAYS = [1, 2, 3, 4, 5]  # isodow: segunda a sexta
HEATMAP_PAST_DAYS = 56  # 8 semanas para trás...
FUTURE_DAYS = 14  # ...e 2 para frente
RECENT_DAYS = 30
CONVENIO_MONTHS = 6
CONVENIO_SERIES = 4  # os demais viram "Outros"
LEAD_BUCKETS = [(0, 1, "Mesmo dia"), (1, 3, "1–2 dias"), (3, 7, "3–6 dias"), (7, 14, "7–13 dias"), (14, None, "14+ dias")]

_LOCAL = "(c.inicio at time zone 'America/Sao_Paulo')"
_SPECIALTY = "coalesce(nullif(trim(split_part(c.especialidade, ' - ', 1)), ''), 'Não informada')"


class DashboardSource(Protocol):
    async def snapshot(self, hoje: date) -> dict: ...


def business_days(start: date, days: int) -> list[date]:
    return [d for d in (start + timedelta(n) for n in range(days)) if is_business_day(d)]


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _month_start(day: date, months_back: int = 0) -> date:
    index = day.year * 12 + day.month - 1 - months_back
    return date(index // 12, index % 12 + 1, 1)


class PostgresDashboard:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def _rows(self, sql: str, params: dict) -> list[dict]:
        async with self._pool.connection() as conn:
            return await (await conn.execute(sql, params)).fetchall()

    async def snapshot(self, hoje: date) -> dict:
        return {
            "hoje": hoje.isoformat(),
            "visao_geral": await self._overview(hoje),
            "agenda": await self._schedule(hoje),
            "demanda": await self._demand(hoje),
            "atendimento": await self._bot(hoje),
        }

    async def _overview(self, hoje: date) -> dict:
        p = {"hoje": hoje, "mes": _month_start(hoje), "recente": hoje - timedelta(RECENT_DAYS - 1)}
        [c] = await self._rows(
            f"""
            select
              count(*) filter (where c.status = 'agendada' and {_LOCAL}::date between %(hoje)s and %(hoje)s + 6) as proximos_7,
              count(*) filter (where c.status = 'agendada' and {_LOCAL}::date between %(hoje)s - 7 and %(hoje)s - 1) as anteriores_7,
              count(*) filter (where date_trunc('month', {_LOCAL})::date = %(mes)s) as mes_total,
              count(*) filter (where date_trunc('month', {_LOCAL})::date = %(mes)s and c.status = 'cancelada') as mes_canceladas,
              count(*) filter (where date_trunc('month', {_LOCAL})::date = %(mes)s and c.reagendamentos > 0) as mes_remarcadas
            from clinica.consultas c
            """,
            p,
        )
        [n] = await self._rows(
            """
            select count(*) as novos from clinica.relatorio_consultas
            where primeira_pelo_bot and date_trunc('month', inicio_local)::date = %(mes)s
            """,
            p,
        )
        [f] = await self._rows(
            """
            select count(*) as conversaram, count(*) filter (where consultas_marcadas > 0) as marcaram
            from clinica.relatorio_contatos
            where (ultima_mensagem_em at time zone 'America/Sao_Paulo')::date >= %(recente)s
            """,
            p,
        )
        capacity = len(business_days(hoje, 7)) * SLOTS_PER_DAY
        return {
            "proximos_7_dias": c["proximos_7"],
            "anteriores_7_dias": c["anteriores_7"],
            "ocupacao_7_dias": _rate(c["proximos_7"], capacity),
            "capacidade_7_dias": capacity,
            "consultas_mes": c["mes_total"],
            "taxa_cancelamento_mes": _rate(c["mes_canceladas"], c["mes_total"]),
            "taxa_remarcacao_mes": _rate(c["mes_remarcadas"], c["mes_total"]),
            "pacientes_novos_mes": n["novos"],
            "contatos_30_dias": f["conversaram"],
            "conversao_30_dias": _rate(f["marcaram"], f["conversaram"]),
        }

    async def _schedule(self, hoje: date) -> dict:
        start, end = hoje - timedelta(HEATMAP_PAST_DAYS), hoje + timedelta(FUTURE_DAYS - 1)
        p = {"inicio": start, "fim": end, "hoje": hoje}
        cells = await self._rows(
            f"""
            select extract(isodow from {_LOCAL})::int as dia_semana, extract(hour from {_LOCAL})::int as hora,
                   count(*) as consultas
            from clinica.consultas c
            where c.status = 'agendada' and {_LOCAL}::date between %(inicio)s and %(fim)s
            group by 1, 2
            """,
            p,
        )
        counts = {(r["dia_semana"], r["hora"]): r["consultas"] for r in cells}
        window = [start + timedelta(n) for n in range((end - start).days + 1)]
        occurrences = {wd: sum(1 for d in window if d.isoweekday() == wd) for wd in WEEKDAYS}
        heatmap = [
            {
                "dia_semana": wd,
                "hora": h,
                "consultas": counts.get((wd, h), 0),
                "ocupacao": _rate(counts.get((wd, h), 0), occurrences[wd]),
            }
            for wd in WEEKDAYS
            for h in HOURS
        ]
        daily = await self._rows(
            f"""
            select {_LOCAL}::date as dia, count(*) as consultas
            from clinica.consultas c
            where c.status = 'agendada' and {_LOCAL}::date between %(hoje)s and %(hoje)s + {FUTURE_DAYS - 1}
            group by 1
            """,
            p,
        )
        per_day = {r["dia"]: r["consultas"] for r in daily}
        upcoming = [
            {
                "dia": d.isoformat(),
                "consultas": per_day.get(d, 0),
                "ocupacao": _rate(per_day.get(d, 0), SLOTS_PER_DAY),
            }
            for d in business_days(hoje, FUTURE_DAYS)
        ]
        return {
            "mapa_calor": {"inicio": start.isoformat(), "fim": end.isoformat(), "celulas": heatmap},
            "proximos_dias": upcoming,
            "horarios_por_dia": SLOTS_PER_DAY,
        }

    async def _demand(self, hoje: date) -> dict:
        p = {
            "inicio": hoje - timedelta(RECENT_DAYS - 1),
            "fim": hoje + timedelta(FUTURE_DAYS - 1),
            "meses": _month_start(hoje, CONVENIO_MONTHS - 1),
        }
        specialties = await self._rows(
            f"""
            select {_SPECIALTY} as especialidade,
                   count(*) filter (where c.status = 'agendada') as agendadas,
                   count(*) filter (where c.status = 'cancelada') as canceladas,
                   count(*) filter (where c.status = 'agendada' and c.tipo = 'primeira consulta') as primeiras,
                   count(*) filter (where c.status = 'agendada' and c.tipo = 'retorno') as retornos
            from clinica.consultas c
            where {_LOCAL}::date between %(inicio)s and %(fim)s
            group by 1
            order by count(*) desc, 1
            """,
            p,
        )
        insurers = await self._rows(
            f"""
            select date_trunc('month', {_LOCAL})::date as mes,
                   coalesce(nullif(trim(c.convenio), ''), 'Não informado') as convenio,
                   count(*) as consultas
            from clinica.consultas c
            where c.status = 'agendada' and date_trunc('month', {_LOCAL})::date >= %(meses)s
              and {_LOCAL}::date <= %(fim)s
            group by 1, 2
            """,
            p,
        )
        return {
            "periodo": {"inicio": p["inicio"].isoformat(), "fim": p["fim"].isoformat()},
            "especialidades": [dict(r) for r in specialties],
            "convenios": _fold_insurers(insurers, [_month_start(hoje, m) for m in reversed(range(CONVENIO_MONTHS))]),
        }

    async def _bot(self, hoje: date) -> dict:
        start = hoje - timedelta(RECENT_DAYS - 1)
        p = {"inicio": start, "hoje": hoje}
        moves = await self._rows(
            """
            select dia, marcacoes, remarcacoes, cancelamentos from clinica.relatorio_movimentacoes_por_dia
            where dia between %(inicio)s and %(hoje)s
            """,
            p,
        )
        by_day = {r["dia"]: r for r in moves}
        daily = [
            {
                "dia": d.isoformat(),
                **{k: (by_day[d][k] if d in by_day else 0) for k in ("marcacoes", "remarcacoes", "cancelamentos")},
            }
            for d in (start + timedelta(n) for n in range(RECENT_DAYS))
        ]
        [funnel] = await self._rows(
            """
            select
              count(*) as conversaram,
              count(*) filter (where exists (
                select 1 from clinica.consultas c
                where c.contato_id = ct.id and (c.criado_em at time zone 'America/Sao_Paulo')::date >= %(inicio)s
              )) as marcaram,
              count(*) filter (where exists (
                select 1 from clinica.consultas c
                where c.contato_id = ct.id and c.status = 'agendada'
                  and (c.criado_em at time zone 'America/Sao_Paulo')::date >= %(inicio)s
              )) as mantiveram
            from clinica.contatos ct
            where (ct.ultima_mensagem_em at time zone 'America/Sao_Paulo')::date >= %(inicio)s
            """,
            p,
        )
        leads = await self._rows(
            """
            select extract(epoch from c.inicio - c.criado_em) / 86400 as dias
            from clinica.consultas c
            where (c.criado_em at time zone 'America/Sao_Paulo')::date >= %(inicio)s
            """,
            p,
        )
        buckets = []
        for low, high, label in LEAD_BUCKETS:
            n = sum(1 for r in leads if r["dias"] >= low and (high is None or r["dias"] < high))
            buckets.append({"faixa": label, "consultas": n})
        return {
            "periodo": {"inicio": start.isoformat(), "fim": hoje.isoformat()},
            "movimentacoes": daily,
            "funil": [
                {"etapa": "Conversaram com o bot", "contatos": funnel["conversaram"]},
                {"etapa": "Marcaram consulta", "contatos": funnel["marcaram"]},
                {"etapa": "Mantiveram a consulta", "contatos": funnel["mantiveram"]},
            ],
            "antecedencia": buckets,
        }


def _fold_insurers(rows: list[dict], months: list[date]) -> dict:
    """Convênios por mês: os 4 mais usados no período viram séries; o resto vira "Outros".

    O convênio é texto livre (vem da conversa): grafias que só diferem em maiúsculas são o mesmo
    convênio, exibido na grafia mais usada, com a primeira letra maiúscula.
    """
    spellings: dict[str, dict[str, int]] = {}
    for r in rows:
        bucket = spellings.setdefault(r["convenio"].casefold(), {})
        bucket[r["convenio"]] = bucket.get(r["convenio"], 0) + r["consultas"]
    display = {}
    for key, options in spellings.items():
        name = max(options.items(), key=lambda kv: (kv[1], kv[0]))[0]
        display[key] = name[:1].upper() + name[1:]
    totals: dict[str, int] = {}
    for r in rows:
        name = display[r["convenio"].casefold()]
        totals[name] = totals.get(name, 0) + r["consultas"]
    top = [name for name, _ in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))[:CONVENIO_SERIES]]
    series = top + (["Outros"] if len(totals) > len(top) else [])
    grid = {(m, s): 0 for m in months for s in series}
    for r in rows:
        name = display[r["convenio"].casefold()]
        key = (r["mes"], name if name in top else "Outros")
        if key in grid:
            grid[key] += r["consultas"]
    return {
        "series": series,
        "meses": [{"mes": m.isoformat(), **{s: grid[(m, s)] for s in series}} for m in months],
    }


class CachedDashboard:
    """Guarda o último snapshot por `ttl` segundos, para recarregar a página não pesar no banco."""

    def __init__(
        self,
        source: DashboardSource,
        *,
        ttl: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
        today: Callable[[], date] = lambda: datetime.now(TZ).date(),
    ) -> None:
        self._source = source
        self._ttl = ttl
        self._clock = clock
        self._today = today
        self._lock = asyncio.Lock()
        self._value: dict | None = None
        self._expires = 0.0

    async def get(self) -> dict:
        async with self._lock:
            if self._value is None or self._clock() >= self._expires:
                snapshot = await self._source.snapshot(self._today())
                self._value = {**snapshot, "gerado_em": datetime.now(TZ).isoformat(timespec="seconds")}
                self._expires = self._clock() + self._ttl
            return self._value
