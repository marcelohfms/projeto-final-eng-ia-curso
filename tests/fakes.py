"""Fakes e helpers compartilhados pelos testes (sem rede, sem LLM real)."""

import asyncio
import random
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs

import httpx
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent.graph import build_graph
from app.agent.prompts import PromptFile
from app.agent.tools.scheduling import CHAT_ID_PROPERTY, build_scheduling_tools
from app.db.clinic import BookingRecord, PatientDetails
from app.db.names import first_name, name_key
from app.integrations.google.calendar import SCOPES
from app.scheduling.rules import (
    TZ,
)
from app.whatsapp.inbox import Inbox
from app.whatsapp.payload import IncomingMessage

TOKEN = "tok-123"


SYSTEM = "prompt de sistema"


TEST_PROMPT = PromptFile.from_source(
    """---
model: anthropic/claude-haiku-5-5
config:
  effort: low
---
{{role "system"}}
prompt de sistema{{#if contact_name}} para {{contact_name}}{{/if}}{{#if known_patients}} | pacientes: {{#each known_patients}}{{this}};{{/each}}{{/if}}{{#if rag_context}} | rag {{rag_especialidade}}: {{#each rag_context}}{{{titulo}}};{{/each}}{{/if}}
"""
)


def payload(**message_overrides) -> dict:
    message = {
        "id": "5511999999999:MSG1",
        "messageid": "MSG1",
        "chatid": "5511888888888@s.whatsapp.net",
        "sender": "5511888888888@s.whatsapp.net",
        "senderName": "Ana",
        "fromMe": False,
        "isGroup": False,
        "messageType": "Conversation",
        "text": "Olá, preciso de ajuda.",
    }
    message.update(message_overrides)
    return {
        "EventType": "messages",
        "owner": "5511999999999",
        "token": TOKEN,
        "BaseUrl": "x",
        "message": message,
    }


class FakeModel:
    """Imita um chat model: registra o que recebeu e devolve respostas pré-definidas."""

    def __init__(self, replies: list | None = None, error: Exception | None = None):
        self.replies = list(replies if replies is not None else ["Oi! Como posso ajudar?"])
        self.error = error
        self.calls: list[list] = []

    async def ainvoke(self, messages, **kwargs):
        self.calls.append(list(messages))
        if self.error:
            raise self.error
        reply = self.replies.pop(0)
        if isinstance(reply, AIMessage):
            return reply
        return AIMessage(content=reply, response_metadata={"stop_reason": "end_turn"})


def simplify(messages) -> list[tuple[str, str]]:
    return [(m.type, m.text) for m in messages]


class FakeWhatsApp:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []
        self.presence: list[tuple[str, str]] = []

    async def send_text(self, number, text):
        self.sent.append((number, text))

    async def send_presence(self, number, presence="composing", delay_ms=None):
        self.presence.append((number, presence))


def graph_for(model, wa, **kwargs):
    return build_graph(model, wa, prompt=TEST_PROMPT, checkpointer=InMemorySaver(), **kwargs)


async def run(graph, chat: str, text: str) -> dict:
    return await graph.ainvoke(
        {"chat_id": chat, "messages": [HumanMessage(content=text)], "reply": ""},
        {"configurable": {"thread_id": chat}},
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
            raise httpx.HTTPStatusError(
                "404", request=httpx.Request("GET", "x"), response=httpx.Response(404)
            )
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


def tools_for(calendar, *, clinic=None, now=NOW, seed=0):
    tools = build_scheduling_tools(calendar, clinic=clinic, rng=random.Random(seed), clock=lambda: now)
    return {t.name: t for t in tools}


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


REDIRECT = "https://bot.example/oauth/google/callback"


GOOD = {
    "access_token": "a",
    "refresh_token": "refresh-123",
    "scope": " ".join(SCOPES),
    "expires_in": 3600,
}


def token_endpoint(payload: dict, status: int = 200, seen: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(parse_qs(request.content.decode()))
        return httpx.Response(status, json=payload)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def make_inbox(model, debounce=0.05, **inbox_kwargs):
    wa = FakeWhatsApp()
    return Inbox(graph_for(model, wa), wa, debounce_seconds=debounce, **inbox_kwargs), wa


def msg(i: int, text: str, chat: str = "c@s.whatsapp.net") -> IncomingMessage:
    return IncomingMessage(chat_id=chat, message_id=f"M{i}", text=text, sender_name="")


def details(
    nome: str,
    *,
    convenio: str | None = "Vitalis Saúde",
    email: str | None = "paciente@example.com",
    ultima_especialidade: str | None = "Dermatologia",
    ultima_consulta: datetime | None = None,
) -> PatientDetails:
    return PatientDetails(nome, convenio, email, ultima_especialidade, ultima_consulta)


class FakeClinicRepository:
    """Repositório da clínica em memória. `patients` é indexado por chat_id."""

    def __init__(
        self,
        patients: dict[str, list[PatientDetails]] | None = None,
        error: Exception | None = None,
        *,
        reschedule_result: bool = True,
        cancellation_result: bool = True,
    ):
        self.patients = patients or {}
        self.error = error
        self.reschedule_result = reschedule_result
        self.cancellation_result = cancellation_result
        self.calls: list[tuple[str, tuple]] = []

    def _record(self, name: str, *args) -> None:
        self.calls.append((name, args))
        if self.error:
            raise self.error

    async def touch_contact(self, chat_id: str, nome_whatsapp: str) -> None:
        self._record("touch_contact", chat_id, nome_whatsapp)

    async def known_patients(self, chat_id: str) -> list[str]:
        self._record("known_patients", chat_id)
        pacientes = self.patients.get(chat_id, [])
        keys = [name_key(first_name(p.nome)) for p in pacientes]
        return [p.nome if keys.count(k) > 1 else first_name(p.nome) for p, k in zip(pacientes, keys)]

    async def patient_details(self, chat_id: str, nome: str) -> PatientDetails | None:
        self._record("patient_details", chat_id, nome)
        pacientes = self.patients.get(chat_id, [])
        chave = name_key(nome)
        exato = next((p for p in pacientes if name_key(p.nome) == chave), None)
        if exato:
            return exato
        candidatos = [p for p in pacientes if name_key(first_name(p.nome)) == chave]
        return candidatos[0] if len(candidatos) == 1 else None

    async def record_booking(self, booking: BookingRecord) -> None:
        self._record("record_booking", booking)

    async def record_reschedule(self, evento_id: str, inicio: datetime, fim: datetime) -> bool:
        self._record("record_reschedule", evento_id, inicio, fim)
        return self.reschedule_result

    async def record_cancellation(self, evento_id: str) -> bool:
        self._record("record_cancellation", evento_id)
        return self.cancellation_result


class FakeKnowledge:
    """Base de conhecimento falsa: roteia para `especialidade` e devolve `trechos`."""

    def __init__(
        self,
        especialidade: str | None = None,
        trechos: list[dict] | None = None,
        error: Exception | None = None,
        lookup_error: Exception | None = None,
        consulta: str = "",
    ):
        self.especialidade = especialidade
        self.lookup_error = lookup_error
        self.consulta = consulta
        self.trechos = trechos if trechos is not None else [{"titulo": "Doc 1", "secao": "S", "conteudo": "texto"}]
        self.error = error
        self.routed: list[list] = []
        self.lookups: list[tuple[str, str]] = []

    async def route(self, messages):
        from app.rag.llm_steps import Rota

        self.routed.append(list(messages))
        if self.error:
            raise self.error
        last = next((m.text for m in reversed(messages) if m.type == "human"), "")
        return Rota(self.especialidade, self.consulta or last)

    async def lookup(self, query, especialidade):
        self.lookups.append((query, especialidade))
        if self.lookup_error:
            raise self.lookup_error
        return self.trechos
