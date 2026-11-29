"""Regras de agenda da clínica e tools de agendamento usadas pelo LLM.

Regras:
- Atendimento de segunda a sexta, das 9h às 18h, em blocos de 1 hora (início às 9h, ..., 17h).
- Manhã: blocos que começam antes das 12h. Tarde: blocos a partir das 12h.
- A busca sugere sempre 3 horários livres aleatórios. Com turno definido, os 3 são do turno;
  sem preferência, são 2 de manhã e 1 à tarde ou 1 de manhã e 2 à tarde (sorteado).

Toda tool que mexe em agendamentos recebe o `chat_id` da conversa pelo estado do grafo
(InjectedState), fora do alcance do modelo: um contato só vê e altera os próprios eventos.
"""

import asyncio
import random
import re
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal, Protocol
from zoneinfo import ZoneInfo

import httpx
from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import InjectedState

TZ = ZoneInfo("America/Sao_Paulo")
OPEN_HOUR = 9
CLOSE_HOUR = 18
AFTERNOON_START_HOUR = 12
SLOT_DURATION = timedelta(hours=1)
MIN_LEAD_TIME = timedelta(hours=1)  # antecedência mínima para marcar
SEARCH_BUSINESS_DAYS = 5  # sem data definida, procura nos próximos 5 dias úteis
SUGGESTIONS = 3
LOOKAHEAD_FOR_LISTING = timedelta(days=180)
CHAT_ID_PROPERTY = "whatsapp_chat_id"

Turno = Literal["manha", "tarde"]

_WEEKDAYS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class CalendarGateway(Protocol):
    async def list_events(
        self, time_min: datetime, time_max: datetime, *, private_property: str | None = None
    ) -> list[dict]: ...
    async def get_event(self, event_id: str) -> dict: ...
    async def create_event(self, body: dict, *, send_updates: str) -> dict: ...
    async def patch_event(self, event_id: str, body: dict, *, send_updates: str) -> dict: ...
    async def delete_event(self, event_id: str, *, send_updates: str) -> None: ...


# --- regras de horário (funções puras) ---------------------------------------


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


def whatsapp_number(chat_id: str) -> str:
    return chat_id.split("@", 1)[0]


# --- tools ---------------------------------------------------------------------


def build_scheduling_tools(
    calendar: CalendarGateway,
    *,
    rng: random.Random | None = None,
    clock: Callable[[], datetime] | None = None,
    event_location: str = "",
) -> list[BaseTool]:
    rng = rng or random.Random()
    clock = clock or (lambda: datetime.now(TZ))
    # Serializa marcações e remarcações: evita dois contatos pegarem o mesmo horário ao mesmo tempo.
    booking_lock = asyncio.Lock()

    async def _busy_for(day: date, *, ignore_event_id: str | None = None) -> list[tuple[datetime, datetime]]:
        start = datetime.combine(day, time(0), tzinfo=TZ)
        events = await calendar.list_events(start, start + timedelta(days=1))
        return busy_intervals(events, ignore_event_id=ignore_event_id)

    async def _check_bookable(slot: datetime, *, ignore_event_id: str | None = None) -> str | None:
        """Retorna o motivo se o horário não puder ser usado, ou None se estiver livre."""
        if not is_valid_slot(slot):
            return "Horário fora do atendimento: segunda a sexta, das 9h às 18h, começando em hora cheia."
        if slot < clock() + MIN_LEAD_TIME:
            return "Esse horário já passou ou está próximo demais. Busque novos horários."
        if not is_free(slot, await _busy_for(slot.date(), ignore_event_id=ignore_event_id)):
            return "Esse horário acabou de ser ocupado. Busque novos horários com buscar_horarios."
        return None

    async def _own_event(event_id: str, chat_id: str) -> dict | None:
        try:
            event = await calendar.get_event(event_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (404, 410):
                return None
            raise
        owner = (event.get("extendedProperties") or {}).get("private", {}).get(CHAT_ID_PROPERTY)
        if owner != chat_id or event.get("status") == "cancelled":
            return None
        return event

    @tool
    async def buscar_horarios(turno: Turno | None = None, data: str | None = None) -> str:
        """Busca 3 horários livres para consulta, sorteados entre os disponíveis.

        Use antes de oferecer qualquer horário ao paciente; nunca sugira horários que não vieram desta ferramenta.

        Args:
            turno: "manha" (9h às 12h) ou "tarde" (12h às 18h). Deixe vazio se o paciente não tiver preferência.
            data: dia desejado no formato AAAA-MM-DD. Deixe vazio para procurar nos próximos dias úteis.
        """
        now = clock()
        day = None
        if data:
            try:
                day = date.fromisoformat(data)
            except ValueError:
                return "Data inválida. Use o formato AAAA-MM-DD."
            if not is_business_day(day):
                return "A clínica não atende nesse dia. O atendimento é de segunda a sexta."
            if day < now.date():
                return "Essa data já passou."

        days = search_days(now, day)
        start = datetime.combine(days[0], time(0), tzinfo=TZ)
        end = datetime.combine(days[-1] + timedelta(days=1), time(0), tzinfo=TZ)
        busy = busy_intervals(await calendar.list_events(start, end))
        chosen = pick_slots(free_slots(days, busy, now), turno, rng)

        if not chosen:
            where = "nesse dia" if day else "nos próximos dias úteis"
            shift = {"manha": " de manhã", "tarde": " à tarde"}.get(turno or "", "")
            return f"Não há horários livres{shift} {where}. Sugira outro dia ou turno."
        lines = [f"- {describe_slot(s)} (inicio={slot_id(s)})" for s in chosen]
        return "Horários disponíveis (ofereça exatamente estes ao paciente):\n" + "\n".join(lines)

    @tool
    async def agendar_consulta(
        inicio: str,
        nome_paciente: str,
        especialidade: str,
        convenio: str,
        tipo_consulta: Literal["primeira consulta", "retorno"],
        chat_id: Annotated[str, InjectedState("chat_id")],
        email: str | None = None,
    ) -> str:
        """Agenda a consulta criando o evento na agenda da clínica.

        Só chame depois que o paciente escolher um dos horários de buscar_horarios e confirmar os dados.

        Args:
            inicio: horário escolhido, exatamente como veio de buscar_horarios (ex.: 2026-12-01T10:00).
            nome_paciente: nome e sobrenome de quem será atendido.
            especialidade: especialidade e profissional (ex.: "Dermatologia - Dra. Camila Torres").
            convenio: nome do convênio ou "particular".
            tipo_consulta: "primeira consulta" ou "retorno".
            email: e-mail do paciente para receber o convite, se ele quiser. Opcional.
        """
        try:
            slot = parse_slot(inicio)
        except ValueError:
            return "Horário inválido. Use o valor de 'inicio' retornado por buscar_horarios."
        if email and not _EMAIL_RE.match(email.strip()):
            return "E-mail inválido. Confirme o e-mail com o paciente ou agende sem e-mail."

        async with booking_lock:
            if problem := await _check_bookable(slot):
                return problem
            body = {
                "summary": f"Consulta: {especialidade} | {nome_paciente}",
                "description": "\n".join(
                    [
                        f"Paciente: {nome_paciente}",
                        f"Especialidade: {especialidade}",
                        f"Convênio: {convenio}",
                        f"Tipo: {tipo_consulta}",
                        f"WhatsApp: {whatsapp_number(chat_id)}",
                        "Agendado pelo assistente virtual no WhatsApp.",
                    ]
                ),
                "start": {"dateTime": slot.isoformat(), "timeZone": str(TZ)},
                "end": {"dateTime": (slot + SLOT_DURATION).isoformat(), "timeZone": str(TZ)},
                "extendedProperties": {"private": {CHAT_ID_PROPERTY: chat_id, "source": "whatsapp-bot"}},
            }
            if event_location:
                body["location"] = event_location
            if email:
                body["attendees"] = [{"email": email.strip()}]
            event = await calendar.create_event(body, send_updates="all" if email else "none")

        invite = " Convite enviado por e-mail." if email else ""
        return f"Consulta agendada para {describe_slot(slot)} (id={event['id']}).{invite}"

    @tool
    async def consultar_agendamentos(chat_id: Annotated[str, InjectedState("chat_id")]) -> str:
        """Lista as próximas consultas agendadas por este contato. Use antes de reagendar ou cancelar."""
        now = clock()
        events = await calendar.list_events(
            now, now + LOOKAHEAD_FOR_LISTING, private_property=f"{CHAT_ID_PROPERTY}={chat_id}"
        )
        upcoming = [e for e in events if e.get("status") != "cancelled" and "dateTime" in e.get("start", {})]
        if not upcoming:
            return "Nenhuma consulta futura encontrada para este contato."
        lines = [
            f"- {describe_slot(datetime.fromisoformat(e['start']['dateTime']))}: {e.get('summary', 'Consulta')} (id={e['id']})"
            for e in upcoming
        ]
        return "Consultas agendadas:\n" + "\n".join(lines)

    @tool
    async def reagendar_consulta(
        evento_id: str, novo_inicio: str, chat_id: Annotated[str, InjectedState("chat_id")]
    ) -> str:
        """Muda o horário de uma consulta existente, mantendo os demais dados do convite.

        Args:
            evento_id: id da consulta, obtido em consultar_agendamentos.
            novo_inicio: novo horário escolhido, exatamente como veio de buscar_horarios.
        """
        try:
            slot = parse_slot(novo_inicio)
        except ValueError:
            return "Horário inválido. Use o valor de 'inicio' retornado por buscar_horarios."

        async with booking_lock:
            event = await _own_event(evento_id, chat_id)
            if event is None:
                return "Consulta não encontrada para este contato. Use consultar_agendamentos."
            if problem := await _check_bookable(slot, ignore_event_id=evento_id):
                return problem
            await calendar.patch_event(
                evento_id,
                {
                    "start": {"dateTime": slot.isoformat(), "timeZone": str(TZ)},
                    "end": {"dateTime": (slot + SLOT_DURATION).isoformat(), "timeZone": str(TZ)},
                },
                send_updates="all",
            )
        return f"Consulta remarcada para {describe_slot(slot)}."

    @tool
    async def cancelar_consulta(evento_id: str, chat_id: Annotated[str, InjectedState("chat_id")]) -> str:
        """Cancela uma consulta e remove o convite da agenda. Confirme com o paciente antes de chamar.

        Args:
            evento_id: id da consulta, obtido em consultar_agendamentos.
        """
        event = await _own_event(evento_id, chat_id)
        if event is None:
            return "Consulta não encontrada para este contato. Use consultar_agendamentos."
        await calendar.delete_event(evento_id, send_updates="all")
        when = describe_slot(datetime.fromisoformat(event["start"]["dateTime"]))
        return f"Consulta de {when} cancelada."

    return [buscar_horarios, agendar_consulta, consultar_agendamentos, reagendar_consulta, cancelar_consulta]
