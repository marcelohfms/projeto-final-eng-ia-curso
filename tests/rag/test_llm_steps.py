from langchain_core.messages import AIMessage, HumanMessage

from app.rag.llm_steps import LLMReranker, SpecialtyRouter
from app.rag.retriever import Chunk


class StructuredFake:
    """Imita model.with_structured_output(Schema): devolve uma instância do schema (ou lança)."""

    def __init__(self, payload=None, error=None):
        self.payload, self.error, self.schema, self.calls = payload, error, None, []

    def with_structured_output(self, schema):
        self.schema = schema
        return self

    async def ainvoke(self, messages):
        self.calls.append(messages)
        if self.error:
            raise self.error
        return self.schema(**self.payload)


def _chunks(n):
    return [Chunk(id=i, titulo=f"T{i}", secao="", content=f"c{i}", especialidade="dermatologia") for i in range(1, n + 1)]


async def test_router_returns_slug_or_none_and_sees_recent_history():
    fake = StructuredFake({"especialidade": "dermatologia"})
    history = [HumanMessage("quero tirar uma pinta"), AIMessage("Posso ajudar."), HumanMessage("e quanto custa?")]
    assert await SpecialtyRouter(fake).route(history) == "dermatologia"
    transcript = fake.calls[0][1].content
    assert "Paciente: quero tirar uma pinta" in transcript and transcript.endswith("Paciente: e quanto custa?")
    assert await SpecialtyRouter(StructuredFake({"especialidade": "nenhuma"})).route(history) is None


async def test_reranker_uses_model_order_and_keeps_top_n():
    reranker = LLMReranker(StructuredFake({"ordem": [3, 1, 3, 99, 2]}), top_n=2)
    assert [c.id for c in await reranker.rerank("q", _chunks(5))] == [3, 1]


async def test_reranker_fills_missing_positions_in_rrf_order():
    reranker = LLMReranker(StructuredFake({"ordem": [4]}), top_n=4)
    assert [c.id for c in await reranker.rerank("q", _chunks(5))] == [4, 1, 2, 3]


async def test_reranker_falls_back_to_rrf_order_on_error():
    reranker = LLMReranker(StructuredFake(error=RuntimeError("api fora")), top_n=4)
    assert [c.id for c in await reranker.rerank("q", _chunks(6))] == [1, 2, 3, 4]
