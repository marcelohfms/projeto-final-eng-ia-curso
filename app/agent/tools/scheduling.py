"""Tools de agendamento expostas ao LLM, sobre as regras de `app.scheduling.rules`.

Toda tool que mexe em agendamentos recebe o `chat_id` da conversa pelo estado do grafo
(InjectedState), fora do alcance do modelo: um contato só vê e altera os próprios eventos.
"""

import asyncio
import logging
import random
import re
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal, Protocol

import httpx
from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import InjectedState

from app.db.clinic import BookingRecord, ClinicRepository
from app.scheduling.rules import (
    MIN_LEAD_TIME,
    SLOT_DURATION,
    TZ,
    Turno,
    busy_intervals,
    describe_slot,
    free_slots,
    is_business_day,
    is_free,
    is_valid_slot,
    parse_slot,
    pick_slots,
    search_days,
    slot_id,
)
from app.whatsapp.payload import phone_from_chat_id

logger = logging.getLogger(__name__)

LOOKAHEAD_FOR_LISTING = timedelta(days=180)
CHAT_ID_PROPERTY = "whatsapp_chat_id"
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class CalendarGateway(Protocol):
    async def list_events(
        self, time_min: datetime, time_max: datetime, *, private_property: str | None = None
    ) -> list[dict]: ...
    async def get_event(self, event_id: str) -> dict: ...
    async def create_event(self, body: dict, *, send_updates: str) -> dict: ...
    async def patch_event(self, event_id: str, body: dict, *, send_updates: str) -> dict: ...
    async def delete_event(self, event_id: str, *, send_updates: str) -> None: ...


def build_scheduling_tools(
    calendar: CalendarGateway,
    *,
    clinic: ClinicRepository | None = None,
    rng: random.Random | None = None,
    clock: Callable[[], datetime] | None = None,
    event_location: str = "",
) -> list[BaseTool]:
    rng = rng or random.Random()
    clock = clock or (lambda: datetime.now(TZ))
    # Serializa marcações e remarcações: evita dois contatos pegarem o mesmo horário ao mesmo tempo.
    booking_lock = asyncio.Lock()

    async def _record(action: str, call: Awaitable, *, evento_id: str, chat_id: str) -> None:
        """Grava no banco depois da agenda; uma falha é só logada e nunca muda o que a tool devolve."""
        try:
            await call
        except Exception:
            logger.exception("Falha ao gravar %s no banco (evento_id=%s chat_id=%s)", action, evento_id, chat_id)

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
        contact_name: Annotated[str, InjectedState("contact_name")],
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
                        f"WhatsApp: {phone_from_chat_id(chat_id)}",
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

        if clinic:
            await _record(
                "agendamento",
                clinic.record_booking(
                    BookingRecord(
                        chat_id=chat_id,
                        contact_name=contact_name,
                        nome_paciente=nome_paciente,
                        convenio=convenio,
                        email=email.strip() if email else None,
                        evento_id=event["id"],
                        especialidade=especialidade,
                        tipo_consulta=tipo_consulta,
                        inicio=slot,
                        fim=slot + SLOT_DURATION,
                    )
                ),
                evento_id=event["id"],
                chat_id=chat_id,
            )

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
        if clinic:
            await _record(
                "remarcação",
                clinic.record_reschedule(evento_id, slot, slot + SLOT_DURATION),
                evento_id=evento_id,
                chat_id=chat_id,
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
        if clinic:
            await _record("cancelamento", clinic.record_cancellation(evento_id), evento_id=evento_id, chat_id=chat_id)
        when = describe_slot(datetime.fromisoformat(event["start"]["dateTime"]))
        return f"Consulta de {when} cancelada."

    tools = [buscar_horarios, agendar_consulta, consultar_agendamentos, reagendar_consulta, cancelar_consulta]
    if clinic is None:
        return tools

    @tool
    async def dados_paciente(nome: str, chat_id: Annotated[str, InjectedState("chat_id")]) -> str:
        """Consulta o cadastro de um paciente deste contato (convênio, e-mail e última consulta).

        Só chame depois que a pessoa indicou para qual paciente é o atendimento.

        Args:
            nome: nome do paciente, como a pessoa informou (primeiro nome ou nome completo).
        """
        try:
            paciente = await clinic.patient_details(chat_id, nome)
        except Exception:
            logger.exception("Falha ao consultar o cadastro do paciente", extra={"chat_id": chat_id})
            return "Não consegui consultar o cadastro agora; pergunte os dados ao paciente."
        if paciente is None:
            return "Paciente não encontrado para este número; confirme o nome completo ou trate como paciente novo."
        if paciente.ultima_consulta is None:
            ultima = "nenhuma"
        else:
            ultima = f"{paciente.ultima_especialidade} em {describe_slot(paciente.ultima_consulta)}"
        return (
            f"Cadastro de {paciente.nome}:\n"
            f"- Convênio: {paciente.convenio or 'não informado'}\n"
            f"- E-mail: {paciente.email or 'não informado'}\n"
            f"- Última consulta: {ultima}"
        )

    return [*tools, dados_paciente]
