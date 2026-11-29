from langchain_core.messages import HumanMessage

from app.agent.graph import build_graph
from app.db.migrations import apply_migrations, secure_langgraph_tables
from app.db.pool import build_checkpointer
from tests.fakes import TEST_PROMPT, FakeModel, FakeWhatsApp, simplify

TABELAS_CLINICA = ["contatos", "pacientes", "consultas", "consulta_eventos", "schema_migrations"]


async def test_migrations_are_idempotent(db_pool):
    assert await apply_migrations(db_pool) == []  # a fixture já aplicou
    async with db_pool.connection() as conn:
        rows = await (await conn.execute("select versao from clinica.schema_migrations")).fetchall()
    assert [r["versao"] for r in rows] == ["0001_clinica", "0002_relatorios", "0003_documents_rag"]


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


async def test_runner_revokes_anon_privileges(db_pool):
    async with db_pool.connection() as conn:
        await conn.execute(
            "do $$ begin if not exists (select 1 from pg_roles where rolname = 'anon') "
            "then create role anon; end if; end $$",
            prepare=False,
        )
    try:
        async with db_pool.connection() as conn:
            await conn.execute("grant usage on schema clinica to anon")
            await conn.execute("grant select on clinica.contatos, clinica.schema_migrations to anon")
        await apply_migrations(db_pool)
        await secure_langgraph_tables(db_pool)
        async with db_pool.connection() as conn:
            row = await (
                await conn.execute(
                    "select has_table_privilege('anon', 'clinica.contatos', 'select') as contatos, "
                    "has_table_privilege('anon', 'clinica.schema_migrations', 'select') as migracoes, "
                    "has_schema_privilege('anon', 'clinica', 'usage') as schema_clinica"
                )
            ).fetchone()
        assert row == {"contatos": False, "migracoes": False, "schema_clinica": False}
    finally:
        async with db_pool.connection() as conn:
            await conn.execute("drop owned by anon")
            await conn.execute("drop role if exists anon")


async def test_aprune_keeps_single_checkpoint(db_pool):
    saver = await build_checkpointer(db_pool)
    graph = build_graph(
        FakeModel(["r1", "r2", "r3"]), FakeWhatsApp(), prompt=TEST_PROMPT, history_limit=100, checkpointer=saver
    )
    config = {"configurable": {"thread_id": "a"}}
    for texto in ["um", "dois", "três"]:
        await graph.ainvoke({"chat_id": "a", "messages": [HumanMessage(content=texto)], "reply": ""}, config)
        await saver.aprune(["a"], strategy="keep_latest")

    async with db_pool.connection() as conn:
        row = await (await conn.execute("select count(*) as n from langgraph.checkpoints where thread_id = 'a'")).fetchone()
    assert row["n"] == 1

    state = await graph.aget_state(config)
    assert simplify(state.values["messages"])[-2:] == [("human", "três"), ("ai", "r3")]
