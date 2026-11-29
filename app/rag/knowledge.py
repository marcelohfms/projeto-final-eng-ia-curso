"""Base de conhecimento usada pelo grafo: rotear a pergunta e buscar os trechos para o contexto."""

from collections.abc import Sequence
from typing import Protocol

from langchain_core.messages import AnyMessage

from app.rag.llm_steps import Rota
from app.rag.retriever import Chunk


class Router(Protocol):
    async def route(self, messages: Sequence[AnyMessage]) -> Rota: ...


class Searcher(Protocol):
    async def search(self, query: str, especialidade: str) -> list[Chunk]: ...


class Reranker(Protocol):
    async def rerank(self, query: str, chunks: Sequence[Chunk]) -> list[Chunk]: ...


class KnowledgeBase:
    def __init__(self, router: Router, searcher: Searcher, reranker: Reranker) -> None:
        self._router = router
        self._searcher = searcher
        self._reranker = reranker

    async def route(self, messages: Sequence[AnyMessage]) -> Rota:
        return await self._router.route(messages)

    async def lookup(self, query: str, especialidade: str) -> list[dict]:
        """Os trechos finais (já reordenados), no formato que o prompt recebe."""
        candidates = await self._searcher.search(query, especialidade)
        best = await self._reranker.rerank(query, candidates)
        return [{"titulo": c.titulo, "secao": c.secao, "conteudo": c.content} for c in best]
