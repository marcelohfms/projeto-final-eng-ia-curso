"""Regras da agenda da clínica, sem I/O (funções puras, fáceis de testar).

- Atendimento de segunda a sexta, das 9h às 18h, em blocos de 1 hora (início às 9h, ..., 17h).
- Manhã: blocos que começam antes das 12h. Tarde: blocos a partir das 12h.
- Sugestões: sempre 3 horários livres aleatórios. Com turno definido, os 3 são do turno;
  sem preferência, 2 de manhã e 1 à tarde ou 1 de manhã e 2 à tarde (sorteado).
"""

import random
from datetime import date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Sao_Paulo")
OPEN_HOUR = 9
CLOSE_HOUR = 18
AFTERNOON_START_HOUR = 12
SLOT_DURATION = timedelta(hours=1)
MIN_LEAD_TIME = timedelta(hours=1)  # antecedência mínima para marcar
SEARCH_BUSINESS_DAYS = 5  # sem data definida, procura nos próximos 5 dias úteis
SUGGESTIONS = 3
_WEEKDAYS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
Turno = Literal["manha", "tarde"]


def is_business_day(day: date) -> bool:
    return day.weekday() < 5


def day_slots(day: date) -> list[datetime]:
    if not is_business_day(day):
        return []
    return [datetime.combine(day, time(hour), tzinfo=TZ) for hour in range(OPEN_HOUR, CLOSE_HOUR)]


def is_valid_slot(start: datetime) -> bool:
    start = start.astimezone(TZ)
    return (
        is_business_day(start.date())
        and OPEN_HOUR <= start.hour < CLOSE_HOUR
        and start.minute == 0
        and start.second == 0
        and start.microsecond == 0
    )


def is_morning(slot: datetime) -> bool:
    return slot.astimezone(TZ).hour < AFTERNOON_START_HOUR


def parse_slot(value: str) -> datetime:
    """Aceita 'AAAA-MM-DDTHH:MM' (horário de São Paulo) ou ISO com fuso."""
    parsed = datetime.fromisoformat(value.strip())
    return parsed.replace(tzinfo=TZ) if parsed.tzinfo is None else parsed.astimezone(TZ)


def slot_id(slot: datetime) -> str:
    return slot.astimezone(TZ).strftime("%Y-%m-%dT%H:%M")


def describe_slot(slot: datetime) -> str:
    slot = slot.astimezone(TZ)
    return f"{_WEEKDAYS[slot.weekday()]}, {slot:%d/%m} às {slot.hour}h"


def search_days(now: datetime, day: date | None = None) -> list[date]:
    """Dias a pesquisar: o dia pedido, ou os próximos dias úteis a partir de hoje."""
    if day is not None:
        return [day]
    days: list[date] = []
    current = now.astimezone(TZ).date()
    while len(days) < SEARCH_BUSINESS_DAYS:
        if is_business_day(current):
            days.append(current)
        current += timedelta(days=1)
    return days


def busy_intervals(events: list[dict], *, ignore_event_id: str | None = None) -> list[tuple[datetime, datetime]]:
    intervals = []
    for event in events:
        if event.get("status") == "cancelled" or event.get("transparency") == "transparent":
            continue
        if ignore_event_id and event.get("id") == ignore_event_id:
            continue
        start, end = event.get("start", {}), event.get("end", {})
        if "dateTime" in start:
            intervals.append((datetime.fromisoformat(start["dateTime"]), datetime.fromisoformat(end["dateTime"])))
        elif "date" in start:  # evento de dia inteiro marcado como ocupado
            first = datetime.combine(date.fromisoformat(start["date"]), time(0), tzinfo=TZ)
            last = datetime.combine(date.fromisoformat(end["date"]), time(0), tzinfo=TZ)
            intervals.append((first, last))
    return intervals


def is_free(slot: datetime, busy: list[tuple[datetime, datetime]]) -> bool:
    end = slot + SLOT_DURATION
    return all(not (slot < busy_end and busy_start < end) for busy_start, busy_end in busy)


def free_slots(days: list[date], busy: list[tuple[datetime, datetime]], now: datetime) -> list[datetime]:
    earliest = now + MIN_LEAD_TIME
    return [slot for day in days for slot in day_slots(day) if slot >= earliest and is_free(slot, busy)]


def pick_slots(free: list[datetime], turno: Turno | None, rng: random.Random) -> list[datetime]:
    """Sorteia até 3 horários seguindo a regra de turno."""
    morning = [s for s in free if is_morning(s)]
    afternoon = [s for s in free if not is_morning(s)]

    if turno == "manha":
        chosen = rng.sample(morning, min(SUGGESTIONS, len(morning)))
    elif turno == "tarde":
        chosen = rng.sample(afternoon, min(SUGGESTIONS, len(afternoon)))
    else:
        n_morning, n_afternoon = rng.choice([(2, 1), (1, 2)])
        # Se um turno não tiver horários suficientes, completa com o outro.
        n_morning = min(n_morning, len(morning))
        n_afternoon = min(SUGGESTIONS - n_morning, len(afternoon))
        n_morning = min(SUGGESTIONS - n_afternoon, len(morning))
        chosen = rng.sample(morning, n_morning) + rng.sample(afternoon, n_afternoon)
    return sorted(chosen)
