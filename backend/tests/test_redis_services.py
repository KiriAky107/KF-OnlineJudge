import asyncio
import os
from contextlib import AsyncExitStack
from hashlib import sha256
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from redis.exceptions import ConnectionError

from kf_oj.contracts.site import SiteBranding
from kf_oj.core.settings import Settings
from kf_oj.infra import redis


def test_degraded_redis_preserves_cache_revisions_and_rate_limits(monkeypatch):
    now = 0.0
    monkeypatch.setattr(redis, "monotonic", lambda: now)
    settings = Settings(_env_file=None, redis_url=SecretStr("redis://localhost"))
    transport = AsyncMock()
    transport.ping.side_effect = ConnectionError
    monkeypatch.setattr(redis.Redis, "from_url", lambda *_args, **_kwargs: transport)
    load = AsyncMock(
        return_value=SiteBranding(
            site_name="Old", public_registration_enabled=False, logo_url=None, favicon_url=None
        )
    )

    async def exercise():
        nonlocal now
        assert await redis.RedisServices(Settings(_env_file=None)).health() == "disabled"
        services = redis.RedisServices(settings)
        assert await services.health() == "degraded"
        for _ in range(2):
            assert (
                await services.public_value("site", "1", SiteBranding, load, ttl=60)
            ).site_name == "Old"
        load.assert_awaited_once()
        load.return_value = SiteBranding(
            site_name="New", public_registration_enabled=False, logo_url=None, favicon_url=None
        )
        assert (
            await services.public_value("site", "2", SiteBranding, load, ttl=60)
        ).site_name == "New"
        assert await services.retry_after("post", "account", limit=1, seconds=3) == 0
        assert await services.retry_after("post", "account", limit=1, seconds=3) == 3
        now = 3.0
        assert await services.retry_after("post", "account", limit=1, seconds=3) == 0
        now = 5.0
        transport.ping.side_effect = None
        transport.ping.return_value = True
        assert await services.health() == "connected"
        await services.aclose()

    asyncio.run(exercise())


def test_redis_lua_window_and_lease_fencing():
    socket = os.environ.get("KF_OJ_TEST_REDIS_SOCKET")
    if not socket:
        pytest.skip("Redis 7 acceptance requires KF_OJ_TEST_REDIS_SOCKET for an isolated server")
    prefix = f"kfoj-test:{uuid4().hex}:"
    settings = Settings(
        _env_file=None, redis_url=SecretStr(f"unix://{socket}"), redis_key_prefix=prefix
    )

    async def exercise():
        left, right = redis.RedisServices(settings), redis.RedisServices(settings)
        rate_key = f"{prefix}rate:post:{sha256(b'account').hexdigest()}"
        lock_key = f"{prefix}lock:task"
        async with Redis(unix_socket_path=socket) as server:
            try:
                assert await left.health() == await right.health() == "connected"
                decisions = await asyncio.gather(
                    left.retry_after("post", "account", limit=1, seconds=60),
                    right.retry_after("post", "account", limit=1, seconds=60),
                )
                assert decisions.count(0) == 1
                assert 1 <= max(decisions) <= 60
                (admitted,) = await server.zrange(rate_key, 0, -1)
                await server.zadd(rate_key, {admitted: 0})
                assert await right.retry_after("post", "account", limit=1, seconds=60) == 0

                async with AsyncExitStack() as hold_replacement:
                    async with right.lease("task", milliseconds=60_000) as acquired:
                        assert acquired
                        async with left.lease("task", milliseconds=60_000) as competing:
                            assert not competing
                        await server.pexpireat(lock_key, 0)
                        assert await hold_replacement.enter_async_context(
                            left.lease("task", milliseconds=60_000)
                        )
                    async with right.lease("task", milliseconds=60_000) as competing:
                        assert not competing
                assert await server.exists(lock_key) == 0
            finally:
                await server.delete(rate_key, lock_key)
                await left.aclose()
                await right.aclose()

    asyncio.run(exercise())
