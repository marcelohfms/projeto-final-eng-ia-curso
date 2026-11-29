from psycopg.types.json import Jsonb

from app.rag.retriever import HybridRetriever

DIM = 1536


def _vec(axis: int, weight: float = 1.0) -> list[float]:
    v = [0.0] * DIM
    v[axis] = weight
    v[DIM - 1] = 0.1  # evita vetor nulo
    return v


class FakeEmbedder:
    def __init__(self, vector):
        self.vector = vector

    async def aembed_query(self, text):
        return self.vector


async def _insert(pool, rows):
    async with pool.connection() as conn:
        for titulo, content, esp, axis in rows:
            vec = "[" + ",".join(str(x) for x in _vec(axis)) + "]"
            await conn.execute(
                "insert into public.documents (document, content, metadata, embedding) values (%s, %s, %s, %s::vector)",
                (titulo, content, Jsonb({"especialidade": esp, "secao": "S"}), vec),
            )


async def _ids(pool, titulos):
    async with pool.connection() as conn:
        rows = await (await conn.execute("select id, document from public.documents")).fetchall()
    by_title = {r["document"]: r["id"] for r in rows}
    return [by_title[t] for t in titulos]


async def test_hybrid_search_filters_specialty_and_fuses_both_methods(db_pool):
    await _insert(db_pool, [
        ("Biópsia", "A biópsia de pele é feita no consultório da dermatologia.", "dermatologia", 1),
        ("Crioterapia", "A crioterapia remove verrugas com nitrogênio líquido.", "dermatologia", 2),
        ("Valores", "Consulta de dermatologia custa R$ 350.", "dermatologia", 3),
        ("Cardio", "O eletrocardiograma e a biópsia não se aplicam aqui.", "cardiologia", 1),
    ])
    retriever = HybridRetriever(db_pool, FakeEmbedder(_vec(2)), per_method=3, candidates=3, max_doc_freq=None)
    chunks = await retriever.search("quanto custa a biópsia?", "dermatologia")
    titles = [c.titulo for c in chunks]
    assert "Cardio" not in titles  # nunca cruza especialidade
    # "Biópsia" aparece nas duas listas (2ª na semântica, 1ª nas palavras-chave) e lidera a fusão;
    # "Crioterapia" é a mais próxima semanticamente, mas não casa nenhuma palavra.
    assert titles[0] == "Biópsia"
    assert set(titles) == {"Biópsia", "Crioterapia", "Valores"}
    assert chunks[0].especialidade == "dermatologia" and chunks[0].secao == "S"


async def test_keyword_search_uses_or_semantics_and_portuguese_stemming(db_pool):
    await _insert(db_pool, [
        ("Retorno", "O retorno com a mesma profissional é gratuito em até 30 dias.", "dermatologia", 1),
        ("Outro", "Texto sem relação.", "dermatologia", 2),
    ])
    retriever = HybridRetriever(db_pool, FakeEmbedder(_vec(5)), max_doc_freq=None)
    assert await retriever.keyword_ids("retornos gratuitos?", "dermatologia") == await _ids(db_pool, ["Retorno"])
    assert await retriever.keyword_ids("??", "dermatologia") == []


async def test_search_with_no_documents_returns_empty(db_pool):
    retriever = HybridRetriever(db_pool, FakeEmbedder(_vec(1)))
    assert await retriever.search("qualquer coisa", "psicologia") == []


async def test_keyword_lexemes_drop_chat_words_and_corpus_frequent_terms(db_pool):
    # "consulta" aparece em 3 de 4 trechos (75%): comum demais para distinguir.
    await _insert(db_pool, [
        ("A", "Consulta de dermatologia e biópsia de pele.", "dermatologia", 1),
        ("B", "Consulta com crioterapia.", "dermatologia", 2),
        ("C", "Consulta de retorno.", "dermatologia", 3),
        ("D", "Mapeamento de pintas.", "dermatologia", 4),
    ])
    retriever = HybridRetriever(db_pool, FakeEmbedder(_vec(1)), max_doc_freq=0.5)
    lexemes = await retriever.keyword_lexemes("Oi, queria saber se a consulta com biópsia dá pra fazer?")
    assert "bióps" in lexemes or any(l.startswith("bióps") for l in lexemes)
    assert not any(l.startswith(("consult", "oi", "quer", "sab", "pra")) for l in lexemes)
    assert await retriever.keyword_ids("oi, tudo bem? queria saber", "dermatologia") == []  # só conversa
