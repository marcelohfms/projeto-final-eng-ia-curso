import asyncio

from langchain_core.messages import AIMessage

from app.whatsapp.inbox import ERROR_FALLBACK
from app.whatsapp.payload import IncomingMessage, parse_incoming
from tests.fakes import (
    FakeModel,
    make_inbox,
    msg,
    payload,
    simplify,
)


async def test_bot_dedup_and_typing():
    bot, wa = make_inbox(FakeModel(["r1", "r2"]), debounce=0)
    incoming = parse_incoming(payload())
    await asyncio.gather(bot.handle(incoming), bot.handle(incoming))
    assert wa.sent == [(incoming.chat_id, "r1")]
    assert wa.presence == [(incoming.chat_id, "composing")]


async def test_bot_sends_fallback_on_llm_error():
    bot, wa = make_inbox(FakeModel(error=RuntimeError("boom")), debounce=0)
    await bot.handle(msg(1, "oi"))
    assert wa.sent == [("c@s.whatsapp.net", ERROR_FALLBACK)]


async def test_prune_runs_after_each_turn():
    pruned = []

    async def prune(chat_id):
        pruned.append(chat_id)

    bot, wa = make_inbox(FakeModel(["r1"]), debounce=0, prune=prune)
    await bot.handle(msg(1, "oi"))
    assert pruned == ["c@s.whatsapp.net"]


async def test_prune_failure_is_ignored():
    async def prune(chat_id):
        raise RuntimeError("banco fora")

    bot, wa = make_inbox(FakeModel(["r1"]), debounce=0, prune=prune)
    await bot.handle(msg(1, "oi"))
    assert wa.sent == [("c@s.whatsapp.net", "r1")]


async def test_prune_runs_even_when_graph_fails():
    pruned = []

    async def prune(chat_id):
        pruned.append(chat_id)

    bot, wa = make_inbox(FakeModel(error=RuntimeError("boom")), debounce=0, prune=prune)
    await bot.handle(msg(1, "oi"))
    assert wa.sent == [("c@s.whatsapp.net", ERROR_FALLBACK)]
    assert pruned == ["c@s.whatsapp.net"]


async def test_debounce_groups_burst_into_one_reply():
    model = FakeModel(["resposta única"])
    bot, wa = make_inbox(model)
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
    bot, wa = make_inbox(model)
    await bot.handle(msg(1, "primeira"))
    await bot.handle(msg(2, "segunda"))
    assert [c[-1].text for c in model.calls] == ["primeira", "segunda"]
    assert [t for _, t in wa.sent] == ["r1", "r2"]


async def test_debounce_is_per_chat():
    bot, wa = make_inbox(FakeModel(["ra", "rb"]))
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
    bot, wa = make_inbox(model)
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
    bot, wa = make_inbox(FakeModel([""]))
    await bot.handle(msg(1, "oi"))
    assert wa.sent == []
    assert wa.presence == [("c@s.whatsapp.net", "composing"), ("c@s.whatsapp.net", "paused")]


async def test_contact_name_reaches_prompt():
    model = FakeModel(["oi"])
    bot, _ = make_inbox(model, debounce=0)
    await bot.handle(IncomingMessage(chat_id="c", message_id="X", text="olá", sender_name="Ana"))
    assert simplify(model.calls[0])[0] == ("system", "prompt de sistema para Ana")
