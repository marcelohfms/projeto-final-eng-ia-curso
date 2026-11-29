import json

import pytest

from app.rag.ingest import DocChunk, replace_documents


class FakeEmbedder:
    def __init__(self):
        self.calls = 0

    async def aembed_documents(self, texts):
        self.calls += 1
        return [[0.01 * (i + 1)] * 1536 for i, _ in enumerate(texts)]


def _chunk(secao, esp="pediatria"):
    return DocChunk(document="Pediatria — FAQ", content=f"## {secao}\n\ntexto", metadata={"especialidade": esp, "secao": secao})


async def test_replace_documents_backs_up_and_replaces_everything(db_pool, tmp_path):
    async with db_pool.connection() as conn:
        await conn.execute("insert into public.documents (document, content) values ('Velho', 'conteúdo antigo')")
    backup = tmp_path / "backup.json"

    total = await replace_documents(db_pool, [_chunk("Idade"), _chunk("Vacinas")], FakeEmbedder(), backup_path=backup)

    assert total == 2
    saved = json.loads(backup.read_text())
    assert [r["document"] for r in saved] == ["Velho"]
    async with db_pool.connection() as conn:
        rows = await (await conn.execute(
            "select document, metadata, embedding is not null as tem from public.documents order by id")).fetchall()
    assert [(r["document"], r["metadata"]["secao"], r["tem"]) for r in rows] == [
        ("Pediatria — FAQ", "Idade", True), ("Pediatria — FAQ", "Vacinas", True)]


async def test_replace_documents_refuses_empty_input_and_keeps_table(db_pool, tmp_path):
    async with db_pool.connection() as conn:
        await conn.execute("insert into public.documents (document, content) values ('Velho', 'x')")
    with pytest.raises(ValueError):
        await replace_documents(db_pool, [], FakeEmbedder(), backup_path=tmp_path / "b.json")
    async with db_pool.connection() as conn:
        assert (await (await conn.execute("select count(*) n from public.documents")).fetchone())["n"] == 1
