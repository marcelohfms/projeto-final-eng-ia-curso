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


async def test_router_returns_slug_and_standalone_query_from_recent_history():
    fake = StructuredFake({"especialidade": "dermatologia", "consulta": "Quanto custa tirar uma pinta?"})
    history = [HumanMessage("quero tirar uma pinta"), AIMessage("Posso ajudar."), HumanMessage("e quanto custa?")]
    rota = await SpecialtyRouter(fake).route(history)
    assert (rota.especialidade, rota.consulta) == ("dermatologia", "Quanto custa tirar uma pinta?")
    transcript = fake.calls[0][1].content
    assert "Paciente: quero tirar uma pinta" in transcript and transcript.endswith("Paciente: e quanto custa?")


async def test_router_none_and_empty_rewrite_fall_back_to_last_message():
    history = [HumanMessage("qual o endereço?")]
    rota = await SpecialtyRouter(StructuredFake({"especialidade": "nenhuma"})).route(history)
    assert (rota.especialidade, rota.consulta) == (None, "qual o endereço?")
    rota = await SpecialtyRouter(StructuredFake({"especialidade": "pediatria", "consulta": " "})).route(history)
    assert rota.consulta == "qual o endereço?"


async def test_router_window_skips_tool_traffic():
    from langchain_core.messages import ToolMessage

    fake = StructuredFake({"especialidade": "nenhuma"})
    history = [HumanMessage("biópsia de pinta?"), AIMessage("Faz sim.")]
    history += [AIMessage("", tool_calls=[{"name": "x", "id": f"t{i}", "args": {}}]) for i in range(4)]
    history += [ToolMessage("ok", tool_call_id="t0"), HumanMessage("e quanto custa?")]
    await SpecialtyRouter(fake).route(history)
    assert "biópsia de pinta?" in fake.calls[0][1].content


async def test_reranker_uses_model_order_and_keeps_top_n():
    reranker = LLMReranker(StructuredFake({"ordem": [3, 1, 3, 99, 2]}), top_n=2)
    assert [c.id for c in await reranker.rerank("q", _chunks(5))] == [3, 1]


async def test_reranker_fills_missing_positions_in_rrf_order():
    reranker = LLMReranker(StructuredFake({"ordem": [4]}), top_n=4)
    assert [c.id for c in await reranker.rerank("q", _chunks(5))] == [4, 1, 2, 3]


async def test_reranker_skips_model_when_nothing_to_cut():
    fake = StructuredFake({"ordem": [2, 1]})
    assert [c.id for c in await LLMReranker(fake, top_n=4).rerank("q", _chunks(3))] == [1, 2, 3]
    assert fake.calls == []


async def test_reranker_falls_back_to_rrf_order_on_error():
    reranker = LLMReranker(StructuredFake(error=RuntimeError("api fora")), top_n=4)
    assert [c.id for c in await reranker.rerank("q", _chunks(6))] == [1, 2, 3, 4]
