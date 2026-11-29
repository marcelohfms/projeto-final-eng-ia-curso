"""Migrações SQL numeradas, aplicadas no startup sob lock consultivo."""

from pathlib import Path

from psycopg_pool import AsyncConnectionPool

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "db" / "migrations"

_LOCK_KEY = 727274

# Revoga acesso dos roles da API do Supabase, só quando eles existem (Postgres puro não os tem).
REVOKE_SQL = """
do $$
declare r text;
begin
    foreach r in array array['anon', 'authenticated'] loop
        if exists (select 1 from pg_roles where rolname = r) then
            execute format('revoke all on all tables in schema clinica, langgraph from %I', r);
            execute format('revoke usage on schema clinica, langgraph from %I', r);
        end if;
    end loop;
end $$;
"""


async def apply_migrations(pool: AsyncConnectionPool, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Aplica as migrações pendentes e devolve as versões aplicadas nesta chamada."""
    async with pool.connection() as conn:
        await conn.execute("create schema if not exists clinica")
        await conn.execute("create schema if not exists langgraph")
        await conn.execute(
            "create table if not exists clinica.schema_migrations ("
            "versao text primary key, aplicado_em timestamptz not null default now())"
        )
        await conn.execute("alter table clinica.schema_migrations enable row level security")
        await conn.execute(REVOKE_SQL, prepare=False)

    aplicadas: list[str] = []
    for arquivo in sorted(directory.glob("*.sql")):
        versao = arquivo.stem
        async with pool.connection() as conn, conn.transaction():
            await conn.execute("select pg_advisory_xact_lock(%s)", (_LOCK_KEY,))
            cur = await conn.execute("select 1 from clinica.schema_migrations where versao = %s", (versao,))
            if await cur.fetchone():
                continue
            # prepare=False: o arquivo tem vários comandos (prepare_threshold=0 do pool forçaria prepare).
            await conn.execute(arquivo.read_text(encoding="utf-8"), prepare=False)
            await conn.execute("insert into clinica.schema_migrations (versao) values (%s)", (versao,))
            aplicadas.append(versao)

    # Cobre tabelas criadas por migrações novas.
    async with pool.connection() as conn:
        await conn.execute(REVOKE_SQL, prepare=False)
    return aplicadas


async def secure_langgraph_tables(pool: AsyncConnectionPool) -> None:
    """Liga RLS nas tabelas criadas pelo LangGraph e repete o revoke (idempotente)."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select tablename from pg_tables where schemaname = 'langgraph'"
        )
        for row in await cur.fetchall():
            await conn.execute(f'alter table langgraph."{row["tablename"]}" enable row level security')
        await conn.execute(REVOKE_SQL, prepare=False)
