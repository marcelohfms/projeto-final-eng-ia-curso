"""Busca híbrida na tabela public.documents: semântica (pgvector) + palavras-chave (full-text), fundidas com RRF."""

import asyncio
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from psycopg_pool import AsyncConnectionPool

from app.observability import observe, record_embedding, record_sql

RRF_K = 60  # constante clássica do Reciprocal Rank Fusion (Cormack et al., 2009)
MAX_DOC_FREQ = 0.25  # termos presentes em mais que esta fração dos trechos não ajudam a distinguir

# Palavras de conversa de WhatsApp que a lista de stopwords do Postgres (português) não cobre.
CHAT_STOPWORDS = frozenset(
    """
    oi olá ola opa bom boa tarde noite tudo bem obrigado obrigada valeu favor por
    queria quero gostaria saber sabe sei pode posso poderia podem consigo conseguem
    dá da pra pro pras pros vocês você vcs vc tá ta né ne aí ai aqui ali então entao
    só so ainda também tambem mesmo coisa algo alguma algum ver dizer falar perguntar
    tipo assim mais menos muito pouco ok certo sim não nao é e ser ter tem estou está
    """.split()
)
_WORD = re.compile(r"[\wÀ-ÿ]+", re.UNICODE)

# Consultas em constantes: o mesmo texto que roda é o que aparece nos spans do Langfuse.
SQL_FREQUENT_LEXEMES = """
select word from ts_stat('select fts from public.documents')
where ndoc > %(max_doc_freq)s * (select count(*) from public.documents)
"""
SQL_SEMANTIC = """
select id from public.documents
where metadata ->> 'especialidade' = %(especialidade)s and embedding is not null
order by embedding <=> %(embedding)s::vector
limit %(limit)s
"""
SQL_LEXEMES = "select coalesce(tsvector_to_array(to_tsvector('portuguese', %(texto)s)), '{}') as lexemas"
SQL_KEYWORD = """
with q as (
    select to_tsquery('simple', string_agg(quote_literal(l), ' | ')) as q from unnest(%(lexemas)s::text[]) l
)
select d.id from public.documents d, q
where d.metadata ->> 'especialidade' = %(especialidade)s and d.fts @@ q.q
order by ts_rank_cd(d.fts, q.q) desc, d.id
limit %(limit)s
"""
SQL_LOAD = "select id, document, content, metadata from public.documents where id = any(%(ids)s)"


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
        max_doc_freq: float | None = MAX_DOC_FREQ,
        chat_stopwords: frozenset[str] = CHAT_STOPWORDS,
    ) -> None:
        self._pool = pool
        self._embedder = embedder
        self._per_method = per_method
        self._candidates = candidates
        self._rrf_k = rrf_k
        self._max_doc_freq = max_doc_freq
        self._chat_stopwords = chat_stopwords
        self._frequent: frozenset[str] | None = None
        self._frequent_lock = asyncio.Lock()

    async def frequent_lexemes(self) -> frozenset[str]:
        """Lexemas presentes em mais de `max_doc_freq` dos trechos (calculado uma vez por processo)."""
        if self._max_doc_freq is None:
            return frozenset()
        async with self._frequent_lock:
            if self._frequent is None:
                self._frequent = await self._query_frequent_lexemes()
            return self._frequent

    @observe(name="sql_termos_frequentes", capture_input=False, capture_output=False)
    async def _query_frequent_lexemes(self) -> frozenset[str]:
        params = {"max_doc_freq": self._max_doc_freq}
        record_sql(SQL_FREQUENT_LEXEMES, params)
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(SQL_FREQUENT_LEXEMES, params)).fetchall()
        return frozenset(r["word"] for r in rows)

    def strip_chat_words(self, query: str) -> str:
        return " ".join(w for w in _WORD.findall(query) if w.lower() not in self._chat_stopwords)

    @observe(name="sql_busca_semantica", capture_input=False)
    async def semantic_ids(self, embedding: Sequence[float], especialidade: str) -> list[int]:
        params = {"especialidade": especialidade, "embedding": _vector_literal(embedding), "limit": self._per_method}
        record_sql(SQL_SEMANTIC, {**params, "embedding": f"<vetor de {len(embedding)} dimensões>"})
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(SQL_SEMANTIC, params)).fetchall()
        return [r["id"] for r in rows]

    async def keyword_lexemes(self, query: str) -> list[str]:
        """Lexemas da pergunta usados na busca: sem palavras de conversa nem termos comuns demais no corpus."""
        text = self.strip_chat_words(query)
        if not text:
            return []
        lexemes = await self._query_lexemes(text)
        frequent = await self.frequent_lexemes()
        return [lex for lex in lexemes if lex not in frequent]

    @observe(name="sql_lexemas", capture_input=False)
    async def _query_lexemes(self, text: str) -> list[str]:
        params = {"texto": text}
        record_sql(SQL_LEXEMES, params)
        async with self._pool.connection() as conn:
            row = await (await conn.execute(SQL_LEXEMES, params)).fetchone()
        return list(row["lexemas"])

    async def keyword_ids(self, query: str, especialidade: str) -> list[int]:
        # Termos combinados com OU: uma pergunta em linguagem natural não precisa casar todas as palavras;
        # ts_rank_cd premia quem casa mais termos e mais próximos.
        lexemes = await self.keyword_lexemes(query)
        if not lexemes:
            return []
        return await self._query_keyword_ids(lexemes, especialidade)

    @observe(name="sql_busca_palavras_chave", capture_input=False)
    async def _query_keyword_ids(self, lexemes: list[str], especialidade: str) -> list[int]:
        params = {"lexemas": lexemes, "especialidade": especialidade, "limit": self._per_method}
        record_sql(SQL_KEYWORD, params)
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(SQL_KEYWORD, params)).fetchall()
        return [r["id"] for r in rows]

    @observe(name="sql_carregar_trechos", capture_input=False)
    async def _load(self, ids: list[int]) -> list[Chunk]:
        if not ids:
            return []
        params = {"ids": ids}
        record_sql(SQL_LOAD, params)
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(SQL_LOAD, params)).fetchall()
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

    @observe(name="busca_hibrida", as_type="retriever")
    async def search(self, query: str, especialidade: str) -> list[Chunk]:
        """Até `candidates` trechos da especialidade, na ordem do RRF (semântica + palavras-chave)."""
        embedding = await self._embed(query)
        semantic = await self.semantic_ids(embedding, especialidade)
        keyword = await self.keyword_ids(query, especialidade)
        fused = await self._fuse(semantic, keyword)
        return await self._load(fused)

    @observe(name="embedding", as_type="embedding", capture_input=False, capture_output=False)
    async def _embed(self, query: str) -> list[float]:
        # Os embeddings do LangChain não disparam callbacks: sem este span, não apareceriam no trace.
        record_embedding(getattr(self._embedder, "model", ""), query)
        return await self._embedder.aembed_query(query)

    @observe(name="rrf")
    async def _fuse(self, semantic: list[int], keyword: list[int]) -> list[int]:
        return rrf_fuse([semantic, keyword], k=self._rrf_k)[: self._candidates]
