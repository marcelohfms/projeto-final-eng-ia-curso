"""Carga da base de conhecimento: lê docs/rag/<especialidade>/*.md, divide por seção e grava em public.documents.

Formato de cada arquivo:

    ---
    titulo: Dermatologia — Exames e procedimentos
    especialidade: dermatologia
    ---
    # Dermatologia — Exames e procedimentos

    ## Biópsia de pele
    ...

Cada seção "## " vira um trecho (chunk) com seus próprios metadados.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.rag.specialties import ESPECIALIDADES

DOCS_DIR = Path(__file__).resolve().parents[2] / "docs" / "rag"
EMBED_BATCH = 64


@dataclass(frozen=True)
class DocChunk:
    document: str  # título do documento (coluna documents.document)
    content: str  # texto da seção, com o subtítulo
    metadata: dict

    @property
    def embedding_text(self) -> str:
        return f"{self.document}\n{self.content}"


class DocumentEmbedder(Protocol):
    async def aembed_documents(self, texts: list[str]) -> list[list[float]]: ...


def parse_document(text: str, *, source: str = "") -> list[DocChunk]:
    if not text.startswith("---"):
        raise ValueError(f"{source}: falta o cabeçalho (---) com titulo e especialidade")
    _, header, body = text.split("---", 2)
    meta = {}
    for line in header.strip().splitlines():
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip().strip('"')
    titulo, especialidade = meta.get("titulo", ""), meta.get("especialidade", "")
    if not titulo or especialidade not in ESPECIALIDADES:
        raise ValueError(f"{source}: titulo vazio ou especialidade inválida ({especialidade!r})")

    sections: list[tuple[str, list[str]]] = []
    current: tuple[str, list[str]] | None = None
    for line in body.strip().splitlines():
        if line.startswith("## "):
            current = (line[3:].strip(), [])
            sections.append(current)
        elif line.startswith("# ") and current is None:
            continue  # título do documento: já está em `document`
        else:
            if current is None:
                current = ("Introdução", [])
                sections.append(current)
            current[1].append(line)

    chunks = []
    for secao, lines in sections:
        texto = "\n".join(lines).strip()
        if not texto:
            continue
        chunks.append(
            DocChunk(
                document=titulo,
                content=f"## {secao}\n\n{texto}",
                metadata={"especialidade": especialidade, "titulo": titulo, "secao": secao, "fonte": source},
            )
        )
    return chunks


def load_chunks(directory: Path = DOCS_DIR) -> list[DocChunk]:
    chunks: list[DocChunk] = []
    for path in sorted(directory.glob("*/*.md")):
        chunks += parse_document(path.read_text(encoding="utf-8"), source=str(path.relative_to(directory)))
    return chunks


async def export_documents(pool: AsyncConnectionPool, path: Path) -> int:
    """Backup em JSON de tudo o que está na tabela (inclusive embeddings, como texto)."""
    async with pool.connection() as conn:
        cols = [
            r["column_name"]
            for r in await (
                await conn.execute(
                    "select column_name from information_schema.columns where table_schema = 'public' "
                    "and table_name = 'documents' and column_name in ('id', 'content', 'document', 'metadata', 'embedding')"
                )
            ).fetchall()
        ]
        select = ", ".join(f"{c}::text as {c}" if c == "embedding" else c for c in cols)
        rows = await (await conn.execute(f"select {select} from public.documents order by id")).fetchall()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return len(rows)


async def replace_documents(
    pool: AsyncConnectionPool, chunks: Sequence[DocChunk], embedder: DocumentEmbedder, *, backup_path: Path
) -> int:
    """Faz backup, gera os embeddings e só então troca todo o conteúdo da tabela numa transação."""
    if not chunks:
        raise ValueError("Nenhum trecho para carregar: a tabela não foi alterada")
    await export_documents(pool, backup_path)
    vectors: list[list[float]] = []
    for start in range(0, len(chunks), EMBED_BATCH):
        batch = chunks[start : start + EMBED_BATCH]
        vectors += await embedder.aembed_documents([c.embedding_text for c in batch])
    async with pool.connection() as conn, conn.transaction():
        await conn.execute("delete from public.documents")
        for chunk, vector in zip(chunks, vectors, strict=True):
            await conn.execute(
                "insert into public.documents (document, content, metadata, embedding) values (%s, %s, %s, %s::vector)",
                (chunk.document, chunk.content, Jsonb(chunk.metadata), "[" + ",".join(map(str, vector)) + "]"),
            )
    return len(chunks)


def default_backup_path(root: Path) -> Path:
    return root / "backups" / f"documents-{datetime.now():%Y%m%d-%H%M%S}.json"
