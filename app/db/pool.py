"""Pool de conexões Postgres (Supabase) e checkpointer do LangGraph."""

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.db.migrations import secure_langgraph_tables


async def _configure(conn: AsyncConnection) -> None:
    # O checkpointer usa nomes de tabela sem schema; as do LangGraph ficam em `langgraph`.
    # `extensions` é onde o Supabase instala o pgvector (o tipo `vector` da tabela documents).
    await conn.execute("SET search_path TO langgraph, public, extensions")


async def open_pool(
    database_url: str,
    *,
    min_size: int = 1,
    max_size: int = 5,
    timeout: float = 5.0,
    open_timeout: float = 10.0,
) -> AsyncConnectionPool:
    """Abre o pool e falha rápido (exceção) se o banco estiver inacessível."""
    pool = AsyncConnectionPool(
        database_url,
        min_size=min_size,
        max_size=max_size,
        timeout=timeout,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        configure=_configure,
        check=AsyncConnectionPool.check_connection,
        open=False,
    )
    try:
        await pool.open(wait=True, timeout=open_timeout)
    except BaseException:
        await pool.close()
        raise
    return pool


async def build_checkpointer(pool: AsyncConnectionPool) -> AsyncPostgresSaver:
    """Cria o checkpointer, garante as tabelas e liga RLS nelas (idempotente)."""
    saver = AsyncPostgresSaver(conn=pool)
    await saver.setup()
    await secure_langgraph_tables(pool)
    return saver
