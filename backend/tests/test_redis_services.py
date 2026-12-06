import asyncio
import os
import secrets
from contextlib import AsyncExitStack, asynccontextmanager
from hashlib import sha256
from time import monotonic
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from conftest import connect
from pydantic import SecretStr
from redis.asyncio import Redis
from redis.exceptions import ConnectionError
from sqlalchemy import event
from test_maintenance_authority import set_administrator
from test_submission_create import setup_app

from kf_oj.contracts.site import SiteBranding
from kf_oj.contracts.submissions import CreateSubmission
from kf_oj.core.settings import Settings
from kf_oj.infra import redis
from kf_oj.infra.cache_revisions import REVISION_TTL


def test_degraded_redis_preserves_cache_revisions_and_rate_limits(monkeypatch):
    now = 0.0
    monkeypatch.setattr(redis, "monotonic", lambda: now)
    settings = Settings(_env_file=None, redis_url=SecretStr("redis://localhost"))
    transport = AsyncMock()
    transport.ping.side_effect = ConnectionError
    monkeypatch.setattr(redis.Redis, "from_pool", lambda _: transport)
    revision = AsyncMock(return_value="1")
    db = AsyncMock(scalar=revision)
    load = AsyncMock(
        return_value=SiteBranding(
            site_name="Old", public_registration_enabled=False, logo_url=None, favicon_url=None
        )
    )

    @asynccontextmanager
    async def sessions():
        yield db

    async def exercise():
        nonlocal now
        assert await redis.RedisServices(Settings(_env_file=None)).health() == "disabled"
        services = redis.RedisServices(settings)
        assert await services.health() == "degraded"
        for _ in range(2):
            assert (
                await services.public_value(sessions, "site", SiteBranding, load, ttl=60)
            ).site_name == "Old"
        load.assert_awaited_once()
        load.return_value = SiteBranding(
            site_name="New", public_registration_enabled=False, logo_url=None, favicon_url=None
        )
        revision.return_value = "2"
        assert (
            await services.public_value(sessions, "site", SiteBranding, load, ttl=60)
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


def test_public_cache_hits_skip_postgres_and_visibility_commit_invalidates(
    postgres_url, tmp_path, monkeypatch
):
    socket = os.environ.get("KF_OJ_TEST_REDIS_SOCKET")
    if not socket:
        pytest.skip("public cache acceptance requires KF_OJ_TEST_REDIS_SOCKET")
    prefix = f"kfoj-test:{uuid4().hex}:"
    clock_offset = 0
    monkeypatch.setattr(redis, "monotonic", lambda: monotonic() + clock_offset)

    async def exercise():
        nonlocal clock_offset
        app, engine, module = await setup_app(
            postgres_url, tmp_path, redis_url=f"unix://{socket}", redis_key_prefix=prefix
        )
        monkeypatch.setattr(module, "build_engine", lambda _: engine)
        checkouts = 0

        @event.listens_for(engine.sync_engine, "checkout")
        def count_checkout(*_):
            nonlocal checkouts
            checkouts += 1

        async with Redis(unix_socket_path=socket) as server:
            try:
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000"
                    ) as client,
                ):
                    # Advance past the reconnect grace period without sleeping.
                    clock_offset += REVISION_TTL
                    password = secrets.token_urlsafe(24)
                    account = await app.state.identity.create_account("cache_admin", password)
                    version = await app.state.problems.import_directory(tmp_path / "import")
                    evaluation = await app.state.submissions.create(
                        account,
                        CreateSubmission(
                            problem_version_id=version,
                            language="c17",
                            idempotency_key=uuid4(),
                            source="synthetic cache fixture",
                        ),
                    )
                    operator = await connect(postgres_url)
                    try:
                        await set_administrator(operator, account.account_id, True)
                        await operator.execute("""
                            INSERT INTO scheduled_contests (key, title, starts_at, ends_at)
                            VALUES ('cache-fixture', 'Cache fixture', now() - interval '1 hour',
                                now() + interval '1 hour')
                        """)
                    finally:
                        await operator.close()
                    origin = {"Origin": "http://localhost:8000"}
                    login = (
                        await client.post(
                            "/api/v1/auth/login",
                            headers=origin,
                            json={"username": account.username, "password": password},
                        )
                    ).raise_for_status()
                    headers = origin | {"X-CSRF-Token": login.json()["csrf_token"]}
                    catalog = "/api/v1/problems?limit=1&search=fixture"
                    detail = f"/api/v1/problems/versions/{version}"
                    paths = (
                        catalog,
                        detail,
                        "/api/v1/site/branding",
                        "/api/v1/rankings",
                        "/api/v1/rankings/teams",
                        "/api/v1/contests/cache-fixture/standings",
                    )
                    warmed = [(await client.get(path)).raise_for_status().json() for path in paths]
                    (problem,) = warmed[0]["items"]
                    before = checkouts
                    hits = await asyncio.gather(*(client.get(path) for path in paths * 20))
                    assert [response.raise_for_status().json() for response in hits] == warmed * 20
                    assert checkouts == before

                    catalog_revision = f"{prefix}rev:problems"
                    detail_revision = f"{prefix}rev:problem-details"
                    branding_revision = f"{prefix}rev:site:branding"
                    original = await server.mget(
                        catalog_revision, detail_revision, branding_revision
                    )
                    assert all(original)
                    assert problem["accepted_submissions"] == 0
                    operator = await connect(postgres_url)
                    try:
                        async with operator.transaction():
                            await operator.execute("SET LOCAL ROLE kf_oj_coordinator")
                            await operator.execute(
                                """
                                UPDATE evaluations SET state = 'finished', verdict = 'accepted',
                                    final_report_digest = $1 WHERE id = $2
                                """,
                                "a" * 64,
                                evaluation.evaluation_id,
                            )
                    finally:
                        await operator.close()
                    async with asyncio.timeout(2):
                        while await server.get(catalog_revision) is not None:
                            # Redis I/O yields to the commit listener on each probe.
                            pass
                    (updated,) = (await client.get(catalog)).raise_for_status().json()["items"]
                    assert updated["accepted_submissions"] == 1
                    assert await server.get(detail_revision) == original[1]
                    (
                        await client.put(
                            f"/api/v1/admin/problems/{problem['id']}/visibility",
                            headers=headers,
                            json={"visibility": "contest_only"},
                        )
                    ).raise_for_status()
                    assert await server.mget(
                        catalog_revision, detail_revision, branding_revision
                    ) == [
                        None,
                        None,
                        original[2],
                    ]
                    assert (await client.get(catalog)).raise_for_status().json()["items"] == []
                    assert (await client.get(detail)).status_code == 404
            finally:
                keys = [key async for key in server.scan_iter(f"{prefix}*")]
                if keys:
                    await server.delete(*keys)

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
