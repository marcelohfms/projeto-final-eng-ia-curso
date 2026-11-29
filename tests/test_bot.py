import asyncio

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from app.bot import ERROR_FALLBACK, Bot
from app.config import Settings
from app.graph import build_graph, trim_history
from app.main import create_app
from app.webhook import IncomingMessage, parse_incoming

TOKEN = "tok-123"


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
    return {"EventType": "messages", "owner": "5511999999999", "token": TOKEN, "BaseUrl": "x", "message": message}


class FakeLLM:
    def __init__(self, replies: list[str] | None = None, error: Exception | None = None):
        self.replies = list(replies or ["Oi! Como posso ajudar?"])
        self.error = error
        self.calls: list[list[dict]] = []

    async def reply(self, messages):
        self.calls.append(list(messages))
        if self.error:
            raise self.error
        return self.replies.pop(0)


class FakeWhatsApp:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []
        self.presence: list[tuple[str, str]] = []

    async def send_text(self, number, text):
        self.sent.append((number, text))

    async def send_presence(self, number, presence="composing", delay_ms=None):
        self.presence.append((number, presence))


# --- parse_incoming ---------------------------------------------------------


def test_parse_text_message():
    msg = parse_incoming(payload())
    assert msg == IncomingMessage(
        chat_id="5511888888888@s.whatsapp.net", message_id="MSG1", text="Olá, preciso de ajuda.", sender_name="Ana"
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"fromMe": True},
        {"wasSentByApi": True},
        {"isGroup": True, "chatid": "123@g.us"},
        {"text": "   "},
        {"chatid": "status@broadcast"},
        {"chatid": "120363@newsletter"},
    ],
)
def test_parse_ignores(overrides):
    assert parse_incoming(payload(**overrides)) is None


def test_parse_ignores_other_events():
    assert parse_incoming({**payload(), "EventType": "messages_update"}) is None


def test_parse_groups_when_enabled():
    assert parse_incoming(payload(isGroup=True, chatid="123@g.us"), reply_to_groups=True) is not None


# --- grafo ------------------------------------------------------------------


def test_trim_history_starts_with_user():
    msgs = [{"role": "user", "content": "1"}, {"role": "assistant", "content": "2"}, {"role": "user", "content": "3"}]
    assert trim_history(msgs, 2) == [{"role": "user", "content": "3"}]


async def test_graph_keeps_history_per_chat():
    llm, wa = FakeLLM(["r1", "r2", "outra"]), FakeWhatsApp()
    graph = build_graph(llm, wa, checkpointer=InMemorySaver())

    async def send(chat, text):
        await graph.ainvoke(
            {"chat_id": chat, "messages": [{"role": "user", "content": text}], "reply": ""},
            {"configurable": {"thread_id": chat}},
        )

    await send("a", "oi")
    await send("a", "tudo bem?")
    await send("b", "olá")

    assert llm.calls[1] == [
        {"role": "user", "content": "oi"},
        {"role": "assistant", "content": "r1"},
        {"role": "user", "content": "tudo bem?"},
    ]
    assert llm.calls[2] == [{"role": "user", "content": "olá"}]
    assert wa.sent == [("a", "r1"), ("a", "r2"), ("b", "outra")]


async def test_graph_skips_send_on_empty_reply():
    wa = FakeWhatsApp()
    graph = build_graph(FakeLLM([""]), wa, checkpointer=InMemorySaver())
    await graph.ainvoke(
        {"chat_id": "a", "messages": [{"role": "user", "content": "oi"}], "reply": ""},
        {"configurable": {"thread_id": "a"}},
    )
    assert wa.sent == []


# --- Bot --------------------------------------------------------------------


async def test_bot_dedup_and_typing():
    wa = FakeWhatsApp()
    bot = Bot(build_graph(FakeLLM(["r1", "r2"]), wa, checkpointer=InMemorySaver()), wa)
    msg = parse_incoming(payload())
    await asyncio.gather(bot.handle(msg), bot.handle(msg))
    assert wa.sent == [(msg.chat_id, "r1")]
    assert wa.presence == [(msg.chat_id, "composing")]


async def test_bot_sends_fallback_on_llm_error():
    wa = FakeWhatsApp()
    bot = Bot(build_graph(FakeLLM(error=RuntimeError("boom")), wa, checkpointer=InMemorySaver()), wa)
    msg = parse_incoming(payload())
    await bot.handle(msg)
    assert wa.sent == [(msg.chat_id, ERROR_FALLBACK)]


# --- endpoint ---------------------------------------------------------------


def make_client() -> tuple[TestClient, FakeWhatsApp]:
    wa = FakeWhatsApp()
    bot = Bot(build_graph(FakeLLM(["resposta"]), wa, checkpointer=InMemorySaver()), wa)
    settings = Settings(
        uazapi_base_url="http://x",
        uazapi_token=TOKEN,
        anthropic_model="claude-haiku-5-5",
        anthropic_effort="low",
        system_prompt="s",
        history_limit=20,
        reply_to_groups=False,
    )
    return TestClient(create_app(settings=settings, bot=bot)), wa


def test_webhook_accepts_and_replies():
    client, wa = make_client()
    with client:
        r = client.post("/webhook", json=payload())
    assert r.status_code == 200 and r.json() == {"status": "accepted"}
    assert wa.sent == [("5511888888888@s.whatsapp.net", "resposta")]


def test_webhook_rejects_wrong_token():
    client, wa = make_client()
    with client:
        r = client.post("/webhook", json={**payload(), "token": "outro"})
    assert r.status_code == 403
    assert wa.sent == []


def test_webhook_ignores_own_messages():
    client, wa = make_client()
    with client:
        r = client.post("/webhook", json=payload(fromMe=True))
    assert r.json() == {"status": "ignored"}
    assert wa.sent == []
