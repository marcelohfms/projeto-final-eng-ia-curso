"""Traces do Langfuse: exportados para a memória (InMemorySpanExporter), sem servidor."""

import json

import pytest
from langchain_core.messages import AIMessage
from langfuse import Langfuse
from langfuse._client.attributes import LangfuseOtelSpanAttributes as Attr
from langfuse._client.resource_manager import LangfuseResourceManager
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import observability
from app.observability import mark, observe, trace_turn
from app.rag.knowledge import KnowledgeBase
from app.rag.retriever import (
    SQL_FREQUENT_LEXEMES,
    SQL_KEYWORD,
    SQL_LEXEMES,
    SQL_LOAD,
    SQL_SEMANTIC,
    HybridRetriever,
)
from app.whatsapp.inbox import Inbox
from tests.fakes import FakeKnowledge, FakeModel, FakeWhatsApp, graph_for, make_inbox, msg

CHAT = "c@s.whatsapp.net"


@pytest.fixture
def spans(monkeypatch):
    """Liga o Langfuse com um exportador em memória; devolve uma função que lê os spans terminados."""
    monkeypatch.setenv("LANGFUSE_TRACING_ENABLED", "true")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://langfuse.invalid")
    exporter = InMemorySpanExporter()
    client = Langfuse(span_exporter=exporter)

    def finished():
        client.flush()
        return list(exporter.get_finished_spans())

    yield finished
    LangfuseResourceManager.reset()


def by_name(spans, name):
    found = [s for s in spans if s.name == name]
    assert found, f"span {name!r} não encontrado em {[s.name for s in spans]}"
    return found[0]


def tags(span) -> list[str]:
    return list(span.attributes.get(Attr.TRACE_TAGS, ()))


async def test_turn_is_one_trace_in_the_conversation_session(spans):
    bot, wa = make_inbox(FakeModel(["r1"]), debounce=0)
    await bot.handle(msg(1, "oi"))

    finished = spans()
    root = by_name(finished, "turno")
    assert root.parent is None
    assert root.attributes[Attr.TRACE_SESSION_ID] == CHAT
    assert root.attributes[Attr.OBSERVATION_INPUT] == "oi"
    assert {s.context.trace_id for s in finished} == {root.context.trace_id}
    assert by_name(finished, "agent").attributes[Attr.TRACE_SESSION_ID] == CHAT
    assert tags(root) == []
    assert wa.sent == [(CHAT, "r1")]


async def test_failed_turn_is_tagged_as_error(spans):
    bot, wa = make_inbox(FakeModel(error=RuntimeError("boom")), debounce=0)
    await bot.handle(msg(1, "oi"))

    root = by_name(spans(), "turno")
    assert tags(root) == ["erro"]
    assert root.attributes[Attr.OBSERVATION_LEVEL] == "ERROR"


async def test_refusal_and_rag_failure_are_tagged(spans):
    refusal = AIMessage(content="", response_metadata={"stop_reason": "refusal"})
    wa = FakeWhatsApp()
    graph = graph_for(FakeModel([refusal]), wa, knowledge=FakeKnowledge(error=RuntimeError("roteador fora")))
    await Inbox(graph, wa, debounce_seconds=0).handle(msg(1, "oi"))

    root = by_name(spans(), "turno")
    assert sorted(tags(root)) == ["falha_rag", "recusa"]
    assert root.attributes[Attr.OBSERVATION_LEVEL] == "WARNING"


class FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    async def fetchall(self):
        return self._rows

    async def fetchone(self):
        return self._rows[0]


class FakeConnection:
    ROWS = {
        SQL_FREQUENT_LEXEMES: [],
        SQL_SEMANTIC: [{"id": 7}],
        SQL_LEXEMES: [{"lexemas": ["biops"]}],
        SQL_KEYWORD: [{"id": 7}],
        SQL_LOAD: [{"id": 7, "document": "Biópsia", "content": "texto", "metadata": {"especialidade": "dermatologia"}}],
    }

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, sql, params):
        return FakeCursor(self.ROWS[sql])


class FakePool:
    def connection(self):
        return FakeConnection()


class FakeEmbedder:
    model = "text-embedding-3-small"

    async def aembed_query(self, text):
        return [0.1, 0.2, 0.3]


class FakeRouter:
    async def route(self, messages):
        from app.rag.llm_steps import Rota

        return Rota("dermatologia", "biópsia")


class KeepOrder:
    async def rerank(self, query, chunks):
        return list(chunks)


async def test_retriever_sql_spans_nest_inside_the_graph_turn(spans):
    knowledge = KnowledgeBase(FakeRouter(), HybridRetriever(FakePool(), FakeEmbedder()), KeepOrder())
    wa = FakeWhatsApp()
    graph = graph_for(FakeModel(["r1"]), wa, knowledge=knowledge)
    await Inbox(graph, wa, debounce_seconds=0).handle(msg(1, "quanto custa a biópsia?"))

    finished = spans()
    root = by_name(finished, "turno")
    assert {s.context.trace_id for s in finished} == {root.context.trace_id}
    search = by_name(finished, "busca_hibrida")
    assert by_name(finished, "buscar_documentos").context.span_id in _ancestors(search, finished)

    semantic = by_name(finished, "sql_busca_semantica")
    assert semantic.parent.span_id == search.context.span_id
    sql_input = json.loads(semantic.attributes[Attr.OBSERVATION_INPUT])
    assert "order by embedding <=>" in sql_input["sql"]
    assert sql_input["params"] == {"especialidade": "dermatologia", "embedding": "<vetor de 3 dimensões>", "limit": 20}

    embedding = by_name(finished, "embedding")
    assert embedding.attributes[Attr.OBSERVATION_MODEL] == "text-embedding-3-small"
    for name in ("sql_lexemas", "sql_termos_frequentes", "sql_busca_palavras_chave", "rrf", "sql_carregar_trechos"):
        by_name(finished, name)


def _ancestors(span, finished):
    by_id = {s.context.span_id: s for s in finished}
    ids, current = [], span
    while current.parent is not None:
        ids.append(current.parent.span_id)
        current = by_id[current.parent.span_id]
    return ids


async def test_disabled_turn_has_no_callbacks_and_observe_is_transparent():
    @observe(name="x")
    async def double(n):
        return n * 2

    assert not observability.enabled()
    with trace_turn(CHAT, "oi") as turn:
        mark("recusa")
        assert await double(2) == 4
    assert turn.callbacks == []
    assert turn.marks == ["recusa"]
    mark("fora_do_turno")  # sem turno aberto: não faz nada
