"""Monta a base de conhecimento real: OpenAI para embeddings, Postgres para a busca e Claude para rotear e reordenar."""

from langchain_openai import OpenAIEmbeddings
from psycopg_pool import AsyncConnectionPool

from app.agent.llm import build_helper_model
from app.rag.knowledge import KnowledgeBase
from app.rag.llm_steps import LLMReranker, SpecialtyRouter
from app.rag.retriever import HybridRetriever

EMBEDDING_MODEL = "text-embedding-3-small"  # 1536 dimensões, o tamanho da coluna documents.embedding
TOP_DOCUMENTS = 4


def build_embeddings(api_key: str) -> OpenAIEmbeddings:
    return OpenAIEmbeddings(model=EMBEDDING_MODEL, api_key=api_key, timeout=10, max_retries=1)


def build_knowledge_base(pool: AsyncConnectionPool, *, openai_api_key: str, model: str) -> KnowledgeBase:
    helper = build_helper_model(model=model)
    return KnowledgeBase(
        router=SpecialtyRouter(helper),
        searcher=HybridRetriever(pool, build_embeddings(openai_api_key)),
        reranker=LLMReranker(helper, top_n=TOP_DOCUMENTS),
    )
