import asyncio

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.bot import ERROR_FALLBACK, Bot
from app.config import Settings
from app.graph import build_graph, window_start
from app.llm import REFUSAL_FALLBACK
from app.main import create_app
from app.prompts import PromptFile
from app.webhook import IncomingMessage, parse_incoming

TOKEN = "tok-123"
SYSTEM = "prompt de sistema"
TEST_PROMPT = PromptFile.from_source(
    """---
model: anthropic/claude-haiku-5-5
config:
  effort: low
---
{{role "system"}}
prompt de sistema{{#if contact_name}} para {{contact_name}}{{/if}}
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
    return {"EventType": "messages", "owner": "5511999999999", "token": TOKEN, "BaseUrl": "x", "message": message}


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


def test_window_start_begins_on_human():
    msgs = [HumanMessage("1"), AIMessage("2"), HumanMessage("3")]
    assert window_start(msgs, 2) == 2
    assert window_start(msgs, 10) == 0


async def test_graph_keeps_history_per_chat():
    model, wa = FakeModel(["r1", "r2", "outra"]), FakeWhatsApp()
    graph = graph_for(model, wa)

    await run(graph, "a", "oi")
    await run(graph, "a", "tudo bem?")
    await run(graph, "b", "olá")

    assert simplify(model.calls[1]) == [
        ("system", SYSTEM),
        ("human", "oi"),
        ("ai", "r1"),
        ("human", "tudo bem?"),
    ]
    assert simplify(model.calls[2]) == [("system", SYSTEM), ("human", "olá")]
    assert wa.sent == [("a", "r1"), ("a", "r2"), ("b", "outra")]


async def test_graph_prunes_checkpoint_to_history_limit():
    model, wa = FakeModel(["r1", "r2", "r3"]), FakeWhatsApp()
    graph = graph_for(model, wa, history_limit=3)
    for text in ["m1", "m2", "m3"]:
        await run(graph, "a", text)

    state = await graph.aget_state({"configurable": {"thread_id": "a"}})
    assert simplify(state.values["messages"]) == [("human", "m3"), ("ai", "r3")]
    # O modelo nunca recebe mais que a janela, e ela sempre começa no usuário.
    assert simplify(model.calls[2]) == [("system", SYSTEM), ("human", "m2"), ("ai", "r2"), ("human", "m3")]


async def test_graph_stores_only_text_without_thinking():
    response = AIMessage(
        content=[{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": " resposta "}],
        response_metadata={"stop_reason": "end_turn"},
    )
    model, wa = FakeModel([response]), FakeWhatsApp()
    graph = graph_for(model, wa)
    await run(graph, "a", "oi")

    state = await graph.aget_state({"configurable": {"thread_id": "a"}})
    assert state.values["messages"][-1].content == "resposta"
    assert wa.sent == [("a", "resposta")]


async def test_graph_refusal_sends_fallback():
    refusal = AIMessage(content="", response_metadata={"stop_reason": "refusal"})
    wa = FakeWhatsApp()
    await run(graph_for(FakeModel([refusal]), wa), "a", "oi")
    assert wa.sent == [("a", REFUSAL_FALLBACK)]


async def test_graph_skips_send_on_empty_reply():
    wa = FakeWhatsApp()
    result = await run(graph_for(FakeModel([""]), wa), "a", "oi")
    assert wa.sent == []
    assert result["reply"] == ""


async def test_graph_with_langchain_chat_model():
    model = GenericFakeChatModel(messages=iter([AIMessage(content="via LangChain")]))
    wa = FakeWhatsApp()
    await run(graph_for(model, wa), "a", "oi")
    assert wa.sent == [("a", "via LangChain")]


# --- Bot --------------------------------------------------------------------


def make_bot(model, debounce=0.05):
    wa = FakeWhatsApp()
    return Bot(graph_for(model, wa), wa, debounce_seconds=debounce), wa


def msg(i: int, text: str, chat: str = "c@s.whatsapp.net") -> IncomingMessage:
    return IncomingMessage(chat_id=chat, message_id=f"M{i}", text=text, sender_name="")


async def test_bot_dedup_and_typing():
    bot, wa = make_bot(FakeModel(["r1", "r2"]), debounce=0)
    incoming = parse_incoming(payload())
    await asyncio.gather(bot.handle(incoming), bot.handle(incoming))
    assert wa.sent == [(incoming.chat_id, "r1")]
    assert wa.presence == [(incoming.chat_id, "composing")]


async def test_bot_sends_fallback_on_llm_error():
    bot, wa = make_bot(FakeModel(error=RuntimeError("boom")), debounce=0)
    await bot.handle(msg(1, "oi"))
    assert wa.sent == [("c@s.whatsapp.net", ERROR_FALLBACK)]


async def test_debounce_groups_burst_into_one_reply():
    model = FakeModel(["resposta única"])
    bot, wa = make_bot(model)
    tasks = []
    for i, text in enumerate(["oi", "tudo bem?", "qual o preço?"]):
        tasks.append(asyncio.create_task(bot.handle(msg(i, text))))
        await asyncio.sleep(0.01)  # bem menor que o debounce
    await asyncio.gather(*tasks)

    assert len(model.calls) == 1
    assert simplify(model.calls[0])[-1] == ("human", "oi\ntudo bem?\nqual o preço?")
    assert wa.sent == [("c@s.whatsapp.net", "resposta única")]
    assert wa.presence == [("c@s.whatsapp.net", "composing")]


async def test_debounce_separate_after_quiet_period():
    model = FakeModel(["r1", "r2"])
    bot, wa = make_bot(model)
    await bot.handle(msg(1, "primeira"))
    await bot.handle(msg(2, "segunda"))
    assert [c[-1].text for c in model.calls] == ["primeira", "segunda"]
    assert [t for _, t in wa.sent] == ["r1", "r2"]


async def test_debounce_is_per_chat():
    bot, wa = make_bot(FakeModel(["ra", "rb"]))
    await asyncio.gather(bot.handle(msg(1, "a", chat="a@s")), bot.handle(msg(2, "b", chat="b@s")))
    assert sorted(n for n, _ in wa.sent) == ["a@s", "b@s"]


async def test_message_during_generation_goes_to_next_cycle():
    started, release = asyncio.Event(), asyncio.Event()

    class SlowModel(FakeModel):
        async def ainvoke(self, messages, **kwargs):
            self.calls.append(list(messages))
            if len(self.calls) == 1:
                started.set()
                await release.wait()
            return AIMessage(content=f"r{len(self.calls)}", response_metadata={"stop_reason": "end_turn"})

    model = SlowModel()
    bot, wa = make_bot(model)
    first = asyncio.create_task(bot.handle(msg(1, "pergunta")))
    await started.wait()  # Claude está respondendo a primeira
    second = asyncio.create_task(bot.handle(msg(2, "complemento 1")))
    third = asyncio.create_task(bot.handle(msg(3, "complemento 2")))
    await asyncio.sleep(0.1)  # debounce dos complementos termina enquanto a 1ª ainda gera
    release.set()
    await asyncio.gather(first, second, third)

    assert model.calls[0][-1].text == "pergunta"
    assert model.calls[1][-1].text == "complemento 1\ncomplemento 2"
    assert [t for _, t in wa.sent] == ["r1", "r2"]


async def test_empty_reply_clears_typing():
    bot, wa = make_bot(FakeModel([""]))
    await bot.handle(msg(1, "oi"))
    assert wa.sent == []
    assert wa.presence == [("c@s.whatsapp.net", "composing"), ("c@s.whatsapp.net", "paused")]


# --- endpoint ---------------------------------------------------------------


def make_client() -> tuple[TestClient, FakeWhatsApp]:
    bot, wa = make_bot(FakeModel(["resposta"]), debounce=0)
    settings = Settings(
        uazapi_base_url="http://x",
        uazapi_token=TOKEN,
        prompt_file="prompts/clinica.prompt",
        history_limit=20,
        reply_to_groups=False,
        debounce_seconds=0,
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


async def test_contact_name_reaches_prompt():
    model = FakeModel(["oi"])
    bot, _ = make_bot(model, debounce=0)
    await bot.handle(IncomingMessage(chat_id="c", message_id="X", text="olá", sender_name="Ana"))
    assert simplify(model.calls[0])[0] == ("system", "prompt de sistema para Ana")
