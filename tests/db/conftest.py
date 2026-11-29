"""Fixtures dos testes de banco. Pulam quando TEST_DATABASE_URL não está definida."""

import os

import pytest

from app.db.migrations import apply_migrations
from app.db.pool import open_pool


@pytest.fixture
async def db_pool():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL não definida")
    pool = await open_pool(url)
    try:
        async with pool.connection() as conn:
            await conn.execute("drop schema if exists clinica cascade")
            await conn.execute("drop schema if exists langgraph cascade")
        await apply_migrations(pool)
        async with pool.connection() as conn:
            await conn.execute("truncate table public.documents restart identity")
        yield pool
    finally:
        await pool.close()
