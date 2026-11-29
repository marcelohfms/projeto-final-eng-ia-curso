from app.db.migrations import apply_migrations
from app.db.pool import build_checkpointer

TABELAS_CLINICA = ["contatos", "pacientes", "consultas", "consulta_eventos", "schema_migrations"]


async def test_migrations_are_idempotent(db_pool):
    assert await apply_migrations(db_pool) == []  # a fixture já aplicou
    async with db_pool.connection() as conn:
        rows = await (await conn.execute("select versao from clinica.schema_migrations")).fetchall()
    assert [r["versao"] for r in rows] == ["0001_clinica"]


async def test_business_tables_have_rls(db_pool):
    async with db_pool.connection() as conn:
        rows = await (
            await conn.execute(
                """
                select c.relname, c.relrowsecurity
                from pg_class c join pg_namespace n on n.oid = c.relnamespace
                where n.nspname = 'clinica' and c.relkind = 'r'
                """
            )
        ).fetchall()
    rls = {r["relname"]: r["relrowsecurity"] for r in rows}
    assert sorted(rls) == sorted(TABELAS_CLINICA)
    assert all(rls.values())


async def test_checkpointer_tables_live_in_langgraph_schema_with_rls(db_pool):
    await build_checkpointer(db_pool)
    async with db_pool.connection() as conn:
        rows = await (
            await conn.execute("select table_schema from information_schema.tables where table_name = 'checkpoints'")
        ).fetchall()
        assert [r["table_schema"] for r in rows] == ["langgraph"]
        rls = await (
            await conn.execute(
                """
                select c.relname, c.relrowsecurity
                from pg_class c join pg_namespace n on n.oid = c.relnamespace
                where n.nspname = 'langgraph' and c.relkind = 'r'
                """
            )
        ).fetchall()
    assert rls and all(r["relrowsecurity"] for r in rls)
    await build_checkpointer(db_pool)  # idempotente
