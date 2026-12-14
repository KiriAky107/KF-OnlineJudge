"""Check the telemetry API's new authorization and read projections."""

import asyncio
import json
import logging
import secrets
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
from conftest import connect
from redis.exceptions import ConnectionError as RedisConnectionError
from test_identity import restrict_platform_role
from test_maintenance_authority import set_administrator

from kf_oj.api.app import create_app
from kf_oj.api.dependencies import identity_service
from kf_oj.core.settings import Settings
from kf_oj.modules.identity.public import AuthenticationFailed, Principal

ROOT = "/api/v1/admin/observability"


def test_administrator_gate_and_live_process_metrics():
    async def exercise():
        app = create_app(Settings(_env_file=None, environment="test"))
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://localhost"
            ) as client,
        ):
            authenticate = AsyncMock(side_effect=AuthenticationFailed)

            async def test_identity():
                return MagicMock(authenticate=authenticate)

            app.dependency_overrides[identity_service] = test_identity
            paths = ("/tokens", "/cache", "/logs", "/logs?source=audit")
            for path in paths:
                assert (await client.get(ROOT + path)).status_code == 401
            authenticate.side_effect = None
            for role in ("user", "problem_admin"):
                authenticate.return_value = Principal(uuid4(), "reader", role=role)
                for path in paths:
                    assert (await client.get(ROOT + path)).status_code == 403

            for role in ("admin", "super_admin"):
                authenticate.return_value = Principal(uuid4(), "reader", role=role)
                response = await client.get(ROOT + "/cache")
                assert response.status_code == 200
                assert response.headers["Cache-Control"] == "no-store"
                assert response.json()["status"] == "disabled"
                assert response.json()["keyspace_hits"] is None
            assert (await client.get(ROOT + "/tokens?days=0")).status_code == 422

            pipe = MagicMock()
            pipe.info.return_value = pipe
            pipe.__aenter__.return_value = pipe
            pipe.execute = AsyncMock(
                return_value=[
                    {"keyspace_hits": 3, "keyspace_misses": 1, "evicted_keys": 2},
                    {"used_memory": 100, "maxmemory": 200},
                    {"connected_clients": 6},
                    {"uptime_in_seconds": 15},
                ]
            )
            app.state.redis._client = MagicMock(
                pipeline=MagicMock(return_value=pipe), aclose=AsyncMock()
            )
            assert (await client.get(ROOT + "/cache")).json() == {
                "connected": True,
                "status": "connected",
                "keyspace_hits": 3,
                "keyspace_misses": 1,
                "hit_rate": 0.75,
                "used_memory_bytes": 100,
                "maxmemory_bytes": 200,
                "evicted_keys": 2,
                "connected_clients": 6,
                "uptime_seconds": 15,
            }
            pipe.execute.return_value[0].update(keyspace_hits=0, keyspace_misses=0)
            assert (await client.get(ROOT + "/cache")).json()["hit_rate"] is None
            pipe.execute.side_effect = RedisConnectionError
            unavailable = (await client.get(ROOT + "/cache")).json()
            assert unavailable["status"] == "degraded"
            assert unavailable["connected"] is False
            assert unavailable["used_memory_bytes"] is None

            assert (await client.get(ROOT + "/logs?q=API_STARTED")).json()["entries"][0][
                "level"
            ] == "INFO"
            buffer = app.state.application_logs
            record = logging.LogRecord(
                "kf_oj.api", logging.INFO, "", 0, "Platform API stopped", (), None
            )
            for _ in range(500):
                buffer.handle(record)
            assert (await client.get(ROOT + "/logs?q=api_started")).json()["entries"] == []
            logging.getLogger("kf_oj.api").error(
                "unapproved test data: %s", "fixture-sensitive-value"
            )
            result = await client.get(ROOT + "/logs?level=ERROR&q=INFRASTRUCTURE&limit=1")
            assert result.json()["error_count_24h"] == 1
            assert result.json()["entries"][0]["message"] == "infrastructure_event"
            assert "fixture-sensitive-value" not in result.text

    asyncio.run(exercise())


def test_token_and_audit_projections_under_platform_role(postgres_url):
    async def exercise():
        app = create_app(Settings(_env_file=None, environment="test", database_url=postgres_url))
        operator = await connect(postgres_url)
        try:
            async with app.router.lifespan_context(app):
                restrict_platform_role(app.state.sessions.kw["bind"])
                password = secrets.token_urlsafe(24)
                account = await app.state.identity.create_account("telemetry_admin", password)
                owner = account.account_id
                await set_administrator(operator, owner, True)
                session_id = await operator.fetchval(
                    "INSERT INTO learning_agent_sessions(id, owner_id, purpose) "
                    "VALUES (gen_random_uuid(), $1, 'guided_help') RETURNING id",
                    owner,
                )
                for index, (status, usage) in enumerate(
                    [
                        (
                            "succeeded",
                            {
                                "input_tokens": 16,
                                "cached_input_tokens": 12,
                                "output_tokens": 8,
                                "total_tokens": 24,
                            },
                        ),
                        ("failed", None),
                        (
                            "succeeded",
                            {"input_tokens": 80, "output_tokens": 40, "total_tokens": 120},
                        ),
                    ]
                ):
                    run_id = await operator.fetchval(
                        "INSERT INTO learning_agent_runs "
                        "(id, session_id, request_id, skill_version_id, "
                        "configuration_digest, input_digest, state, created_at) VALUES "
                        "(gen_random_uuid(), $1, gen_random_uuid(), gen_random_uuid(), "
                        "repeat('a', 64), repeat('b', 64), $2, now() - $3 * interval '1 day') "
                        "RETURNING id",
                        session_id,
                        status,
                        10 if index == 2 else 0,
                    )
                    await operator.execute(
                        "INSERT INTO learning_agent_model_attempts "
                        "(run_id, owner_id, started_at, expires_at, finished_at, "
                        "reported_usage, provider_requests) "
                        "SELECT id, $2, created_at, created_at + interval '1 minute', "
                        "created_at, $3, 2 "
                        "FROM learning_agent_runs WHERE id = $1",
                        run_id,
                        owner,
                        json.dumps(usage) if usage else None,
                    )
                    if index == 0:
                        step_id = await operator.fetchval(
                            "INSERT INTO learning_agent_steps "
                            "(id, run_id, sequence, kind, invocation_version, "
                            "arguments_digest, state, result_digest) "
                            "VALUES (gen_random_uuid(), $1, 1, 'model', 'fixture', "
                            "repeat('a', 64), "
                            "'succeeded', repeat('b', 64)) RETURNING id",
                            run_id,
                        )
                        await operator.execute(
                            "INSERT INTO learning_agent_checkpoints "
                            "(run_id, step_id, ordinal, output) VALUES ($1, $2, 1, $3)",
                            run_id,
                            step_id,
                            json.dumps({"model": "fixture-model", "text": "private answer"}),
                        )
                origin = "http://localhost:8000"
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app), base_url=origin, headers={"Origin": origin}
                ) as client:
                    login = await client.post(
                        "/api/v1/auth/login",
                        json={"username": account.username, "password": password},
                    )
                    assert login.status_code == 200
                    response = await client.get(ROOT + "/tokens?days=7")
                    assert response.status_code == 200
                    report = response.json()
                    assert report["summary"] == {
                        "input_tokens": 16,
                        "cached_input_tokens": 12,
                        "cache_hit_rate": 0.75,
                        "output_tokens": 8,
                        "total_tokens": 24,
                        "run_count": 2,
                        "provider_request_count": 4,
                        "failed_count": 1,
                        "succeeded_count": 1,
                        "reported_run_count": 1,
                    }
                    assert sum(row["total_tokens"] for row in report["daily"]) == 24
                    assert sum(row["cached_input_tokens"] for row in report["daily"]) == 12
                    assert all(
                        row["cache_hit_rate"] == (0.75 if row["input_tokens"] else None)
                        for row in report["daily"]
                    )
                    purpose = report["by_purpose"][0]
                    assert purpose["name"] == "guided_help"
                    assert purpose["cache_hit_rate"] == 0.75
                    assert [row["name"] for row in report["by_model"]] == ["fixture-model", None]
                    assert [row["cache_hit_rate"] for row in report["by_model"]] == [0.75, None]
                    assert report["recent_runs"][0]["account_id"] == str(owner)
                    assert report["recent_runs"][0]["total_tokens"] is None
                    assert "private answer" not in response.text
                    audit = await client.get(ROOT + "/logs?source=audit&q=BOOTSTRAP")
                    assert audit.status_code == 200
                    assert [event["action"] for event in audit.json()["entries"]] == [
                        "authority_bootstrap"
                    ]
                    mismatch = await client.get(ROOT + "/logs?source=audit&q=authority%25")
                    assert mismatch.json()["entries"] == []
        finally:
            await operator.close()

    asyncio.run(exercise())
