"""Busca híbrida na tabela public.documents: semântica (pgvector) + palavras-chave (full-text), fundidas com RRF."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from psycopg_pool import AsyncConnectionPool

RRF_K = 60  # constante clássica do Reciprocal Rank Fusion (Cormack et al., 2009)


@dataclass(frozen=True)
class Chunk:
    id: int
    titulo: str
    secao: str
    content: str
    especialidade: str


class Embedder(Protocol):
    async def aembed_query(self, text: str) -> list[float]: ...


def rrf_fuse(rankings: Sequence[Sequence[int]], *, k: int = RRF_K) -> list[int]:
    """Funde rankings somando 1/(k + posição) de cada lista; empate fica com o melhor rank isolado."""
    scores: dict[int, float] = defaultdict(float)
    best: dict[int, int] = {}
    for ranking in rankings:
        for position, doc_id in enumerate(ranking, start=1):
            scores[doc_id] += 1 / (k + position)
            best[doc_id] = min(best.get(doc_id, position), position)
    return sorted(scores, key=lambda d: (-scores[d], best[d], d))


def _vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


class HybridRetriever:
    def __init__(
        self,
        pool: AsyncConnectionPool,
        embedder: Embedder,
        *,
        per_method: int = 20,
        candidates: int = 10,
        rrf_k: int = RRF_K,
    ) -> None:
        self._pool = pool
        self._embedder = embedder
        self._per_method = per_method
        self._candidates = candidates
        self._rrf_k = rrf_k

    async def semantic_ids(self, embedding: Sequence[float], especialidade: str) -> list[int]:
        async with self._pool.connection() as conn:
            rows = await (
                await conn.execute(
                    """
                    select id from public.documents
                    where metadata ->> 'especialidade' = %s and embedding is not null
                    order by embedding <=> %s::vector
                    limit %s
                    """,
                    (especialidade, _vector_literal(embedding), self._per_method),
                )
            ).fetchall()
        return [r["id"] for r in rows]

    async def keyword_ids(self, query: str, especialidade: str) -> list[int]:
        # plainto_tsquery junta os termos com AND; trocamos por OR para uma pergunta em linguagem
        # natural não exigir que todas as palavras estejam no trecho. ts_rank_cd premia quem casa mais.
        async with self._pool.connection() as conn:
            rows = await (
                await conn.execute(
                    """
                    with q as (
                        select nullif(replace(plainto_tsquery('portuguese', %s)::text, '&', '|'), '')::tsquery as q
                    )
                    select d.id from public.documents d, q
                    where q.q is not null and d.metadata ->> 'especialidade' = %s and d.fts @@ q.q
                    order by ts_rank_cd(d.fts, q.q) desc, d.id
                    limit %s
                    """,
                    (query, especialidade, self._per_method),
                )
            ).fetchall()
        return [r["id"] for r in rows]

    async def _load(self, ids: list[int]) -> list[Chunk]:
        if not ids:
            return []
        async with self._pool.connection() as conn:
            rows = await (
                await conn.execute(
                    "select id, document, content, metadata from public.documents where id = any(%s)", (ids,)
                )
            ).fetchall()
        by_id = {
            r["id"]: Chunk(
                id=r["id"],
                titulo=r["document"] or (r["metadata"] or {}).get("titulo", ""),
                secao=(r["metadata"] or {}).get("secao", ""),
                content=r["content"] or "",
                especialidade=(r["metadata"] or {}).get("especialidade", ""),
            )
            for r in rows
        }
        return [by_id[i] for i in ids if i in by_id]

    async def search(self, query: str, especialidade: str) -> list[Chunk]:
        """Até `candidates` trechos da especialidade, na ordem do RRF (semântica + palavras-chave)."""
        embedding = await self._embedder.aembed_query(query)
        semantic = await self.semantic_ids(embedding, especialidade)
        keyword = await self.keyword_ids(query, especialidade)
        fused = rrf_fuse([semantic, keyword], k=self._rrf_k)[: self._candidates]
        return await self._load(fused)
