import pytest

from app.db.pool import open_pool


async def test_open_pool_fails_fast_when_unreachable():
    with pytest.raises(Exception):
        await open_pool("postgresql://u:p@127.0.0.1:1/x", open_timeout=1)
