"""One PostgreSQL lifecycle, without a Coordinator, sleeps, or execution privileges."""

import asyncio
import hashlib
import json
import secrets
from pathlib import Path
from uuid import uuid4

import httpx
from conftest import connect
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine

from kf_oj.api.dependencies import current_principal, unsafe_principal
from kf_oj.api.v1.admin_judges import router, worker_router
from kf_oj.core.settings import Settings
from kf_oj.infra.db.session import build_session_factory
from kf_oj.infra.redis import RedisServices
from kf_oj.modules.identity.public import Principal

FIXTURES = Path(__file__).resolve().parents[2] / "tests/fixtures/contracts"


def test_registration_replay_takeover_and_shadow_only(postgres_url):
    async def run():
        admin = Principal(uuid4(), "registry_admin", role="admin")
        db = await connect(postgres_url)
        engine = create_async_engine(
            postgres_url, connect_args={"server_settings": {"role": "kf_oj_platform"}}
        )
        app = FastAPI()
        app.include_router(router)
        app.include_router(worker_router)
        app.state.sessions = build_session_factory(engine)
        app.state.redis = RedisServices(Settings(_env_file=None, environment="test"))
        app.state.redis.budget_sessions = app.state.sessions
        app.dependency_overrides[current_principal] = lambda: admin
        app.dependency_overrides[unsafe_principal] = lambda: admin
        try:
            await db.execute(
                "INSERT INTO accounts (id,username,password_hash) VALUES ($1,$2,$3)",
                admin.account_id,
                admin.username,
                "synthetic-irreversible-placeholder-hash-" * 2,
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as api:
                reg = json.loads((FIXTURES / "judge-node-register.valid.json").read_text())
                token = secrets.token_hex(32)
                reg["new_token_hash"] = hashlib.sha256(token.encode()).hexdigest()
                ticket = await api.post(
                    "/admin/judge-node-enrollments",
                    json={"template": {k: reg[k] for k in ("region", "tags", "capabilities")}},
                )
                assert ticket.status_code == 201
                enroll = {"Authorization": "Bearer " + ticket.json()["ticket"]}
                auth = {"Authorization": "Bearer " + token}
                path = "/internal/judge-nodes/register"
                pulse_path = f"/internal/judge-nodes/{reg['worker_id']}/heartbeat-v2"
                view = "/admin/judge-nodes/v2"
                assert (
                    await api.post(path, json=reg | {"tags": ["extra"]}, headers=enroll)
                ).status_code == 422
                first, again = await asyncio.gather(
                    *(api.post(path, json=reg, headers=enroll) for _ in range(2))
                )
                assert sorted([first.status_code, again.status_code]) == [200, 201]
                assert first.json() == again.json()
                assert (await api.get(view)).json()["ready_slots"] == 0
                other = reg | {"worker_id": str(uuid4())}
                assert (await api.post(path, json=other, headers=enroll)).status_code == 401
                resume = reg | {"auth_mode": "resume"}
                del resume["new_token_hash"]
                assert (await api.post(path, json=resume, headers=auth)).json() == first.json()
                pulse = json.loads((FIXTURES / "judge-node-pulse.valid.json").read_text())
                assert (await api.post(pulse_path, json=pulse, headers=enroll)).status_code == 401
                accepted = await api.post(pulse_path, json=pulse, headers=auth)
                assert accepted.status_code == 200
                assert (
                    await api.post(pulse_path, json=pulse, headers=auth)
                ).json() == accepted.json()
                snapshot = (await api.get(view)).json()
                assert snapshot["ready_slots"] == snapshot["free_slots"] == 1
                assert snapshot["nodes"][0]["reservations"] == 0
                assert token not in str(snapshot) and reg["new_token_hash"] not in str(snapshot)
                conflict = pulse | {"local_draining": True}
                assert (await api.post(pulse_path, json=conflict, headers=auth)).status_code == 409
                drain = conflict | {"heartbeat_seq": 2}
                assert (await api.post(pulse_path, json=drain, headers=auth)).status_code == 200
                assert (await api.get(view)).json()["ready_slots"] == 0
                takeover = resume | {
                    "registration_id": str(uuid4()),
                    "instance_id": str(uuid4()),
                    "previous_epoch": 1,
                }
                assert (await api.post(path, json=takeover, headers=auth)).status_code == 409
                await db.execute(
                    "UPDATE judge_node_sessions SET heartbeat_at=now()-interval '15 seconds'"
                )
                assert (await api.get(view)).json()["nodes"][0]["blocked_by"] == "stale"
                assert (await api.post(path, json=takeover, headers=auth)).json()[
                    "session_epoch"
                ] == 2
                assert (await api.post(pulse_path, json=drain, headers=auth)).status_code == 409
                assert (await api.get(view)).json()["nodes"][0]["heartbeat_at"] is None
                assert await db.fetchval("SELECT count(*) FROM judge_nodes") == 1
                assert await db.fetchval("SELECT count(*) FROM judge_node_audit") == 3
                assert await db.fetchval("SELECT count(*) FROM judge_attempts") == 0
        finally:
            await db.close()
            await engine.dispose()

    asyncio.run(run())
