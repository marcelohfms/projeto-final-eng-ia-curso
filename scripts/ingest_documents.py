"""Substitui TODO o conteúdo de public.documents pelos documentos de docs/rag/ (com backup antes).

Uso: uv run python -m scripts.ingest_documents [--dry-run]
Precisa de DATABASE_URL e OPENAI_API_KEY no ambiente (.env). O backup vai para backups/.
"""

import argparse
import asyncio
import os
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

from app.db.migrations import apply_migrations
from app.db.pool import open_pool
from app.rag.factory import build_embeddings
from app.rag.ingest import default_backup_path, load_chunks, replace_documents

ROOT = Path(__file__).resolve().parents[1]


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="só lê e divide os documentos, sem tocar no banco")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")

    chunks = load_chunks()
    por_especialidade = Counter(c.metadata["especialidade"] for c in chunks)
    docs = len({c.metadata["fonte"] for c in chunks})
    print(f"{docs} documentos, {len(chunks)} trechos: " + ", ".join(f"{k}={v}" for k, v in sorted(por_especialidade.items())))
    if args.dry_run:
        return

    pool = await open_pool(os.environ["DATABASE_URL"])
    try:
        await apply_migrations(pool)
        backup = default_backup_path(ROOT)
        total = await replace_documents(pool, chunks, build_embeddings(os.environ["OPENAI_API_KEY"]), backup_path=backup)
        print(f"Backup do conteúdo anterior: {backup}")
        print(f"public.documents agora tem {total} trechos.")
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
