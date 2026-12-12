import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from conftest import connect
from test_maintenance_authority import set_administrator
from test_submission_create import setup_app

from kf_oj.contracts.self_tests import CreateSelfTest
from kf_oj.contracts.submissions import CreateSubmission
from kf_oj.infra.clangd_completion import SemanticCandidate
from kf_oj.modules.contests import captcha
from kf_oj.modules.contests.public import ContestAccessDenied

ORIGIN = "http://localhost:5173"
POLICY = "/api/v1/admin/contest-schedules/editor-cup/editor-policy"
PROBLEMS = "/api/v1/contests/editor-cup/editor-problems"


def test_editor_policy_controls_registered_accounts_and_assigned_versions(
    postgres_url, tmp_path, monkeypatch
):
    monkeypatch.setattr(captcha, "generate_code", lambda: "AB234")

    async def exercise():
        app, engine, module = await setup_app(postgres_url, tmp_path)
        monkeypatch.setattr(module, "build_engine", lambda _: engine)
        calls = []
        warmups = []

        class Analyzer:
            async def prepare(self, *request):
                warmups.append(request)

            async def complete(self, *request):
                calls.append(request)
                return (SemanticCandidate("push_back", "method"),)

        operator = await connect(postgres_url)
        try:
            async with app.router.lifespan_context(app):
                app.state.editor_completion = Analyzer()
                app.state.editor_completion_slots = asyncio.Semaphore(2)
                app.state.editor_completion_busy = set()
                transport = httpx.ASGITransport(app)

                def client():
                    return httpx.AsyncClient(
                        transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}
                    )

                async def login(http, name, *, admin=False):
                    password = secrets.token_urlsafe(24)
                    identity = await app.state.identity.create_account(name, password)
                    if admin:
                        await set_administrator(operator, identity.account_id, True)
                    response = await http.post(
                        "/api/v1/auth/login", json={"username": name, "password": password}
                    )
                    assert response.status_code == 200
                    http.headers["x-csrf-token"] = response.json()["csrf_token"]
                    return identity

                async with client() as admin, client() as entrant, client() as practice:
                    await login(admin, "editor_admin", admin=True)
                    owner = await login(entrant, "editor_entrant")
                    await login(practice, "editor_practice")
                    version = await app.state.problems.import_directory(tmp_path / "import")
                    editor = f"/api/v1/problems/versions/{version}/editor-completion"
                    payload = {
                        "language": "cpp20",
                        "source": "void f() { arr. }",
                        "line": 0,
                        "character": 15,
                    }
                    now = datetime.now(UTC)
                    scheduled = await admin.post(
                        "/api/v1/admin/contest-schedules",
                        json={
                            "key": "editor-cup",
                            "title": "Editor Cup",
                            "starts_at": (now + timedelta(minutes=3)).isoformat(),
                            "ends_at": (now + timedelta(hours=1)).isoformat(),
                        },
                    )
                    assert scheduled.status_code == 201
                    policy = {
                        "semantic_completion_enabled": False,
                        "version_ids": [str(version)],
                        "judge_node_group": "contest-east",
                    }
                    assert (await entrant.put(POLICY, json=policy)).status_code == 403
                    unknown = policy | {"version_ids": [str(uuid4())]}
                    assert (await admin.put(POLICY, json=unknown)).status_code == 409
                    assert (await admin.put(POLICY, json=policy)).status_code == 409
                    await operator.execute(
                        """INSERT INTO judge_nodes
                        (node_id,display_name,token_hash,max_concurrency,status,last_heartbeat_at,
                         supported_languages,capabilities)
                        VALUES($1,'contest node',repeat('a',64),1,'online',clock_timestamp(),
                               '["c17","cpp20"]','{"tags":["contest-east"],"ready":true}')""",
                        uuid4(),
                    )
                    saved = await admin.put(POLICY, json=policy)
                    assert saved.status_code == 200, saved.text
                    defaults = {
                        "agent_disabled": True,
                        "discussion_disabled": True,
                        "format": "acm",
                        "participation_mode": "individual",
                        "max_team_size": 3,
                        "is_rated": False,
                        "oi_scoring_mode": "best",
                        "freeze_minutes": 0,
                        "public_standings": True,
                        "allow_upsolving": True,
                        "allowed_ip_cidrs": [],
                        "registration_mode": "open",
                    }
                    problem = await app.state.problems.detail(version)
                    assert (await admin.get(POLICY)).json() == policy | defaults | {
                        "titles": {str(version): problem.title},
                        "slugs": {str(version): problem.slug},
                        "password": None,
                    }
                    challenge = await entrant.post(
                        "/api/v1/contests/editor-cup/registration-captcha"
                    )
                    assert challenge.status_code == 200, challenge.text
                    response = await entrant.put(
                        "/api/v1/contests/editor-cup/registration",
                        json={
                            "captcha_id": challenge.json()["captcha_id"],
                            "captcha_code": "AB234",
                        },
                    )
                    assert response.json() == {"confirmed": True, "can_cancel": True}
                    assert (await entrant.get(PROBLEMS)).json() == []
                    assert (await entrant.get(editor)).json() == {"enabled": True}

                    await operator.execute(
                        "UPDATE scheduled_contests SET starts_at=$1 WHERE key='editor-cup'",
                        now - timedelta(minutes=1),
                    )
                    assert (await entrant.get(PROBLEMS)).json()[0]["version_id"] == str(version)
                    assert (await practice.get(PROBLEMS)).json() == []
                    assert (await entrant.get(editor)).json() == {
                        "enabled": False,
                        "reason": "contest_disabled",
                    }
                    denied = await entrant.post(editor, json=payload)
                    assert denied.status_code == 403
                    assert denied.json() == {"detail": "contest_disabled"}
                    preamble = payload | {"source": "#include <vector>\n;\n", "prepare": True}
                    assert (await entrant.post(editor, json=preamble)).json() == []
                    assert not calls and not warmups
                    assert (await practice.post(editor, json=preamble)).json() == []
                    assert len(warmups) == 1
                    assert (await practice.post(editor, json=payload)).json() == [
                        {"name": "push_back", "kind": "method"}
                    ]
                    assert len(calls) == 1
                    assert calls[0][-1] == warmups[0][-1]

                    change = policy | {"semantic_completion_enabled": True}
                    assert (await admin.put(POLICY, json=change)).json() == change | defaults
                    assert (await entrant.post(editor, json=payload)).json()[0][
                        "name"
                    ] == "push_back"
                    assert len(calls) == 2
                    assert calls[0][-1] != calls[1][-1]

                    # Both admission paths must resolve an omitted key after the contest.
                    await operator.execute("UPDATE problems SET visibility='contest_only'")
                    await operator.execute(
                        "UPDATE scheduled_contests SET ends_at=$1, allow_upsolving=false "
                        "WHERE key='editor-cup'",
                        now,
                    )
                    fields = dict(
                        problem_version_id=version,
                        language="c17",
                        source="synthetic",
                        idempotency_key=uuid4(),
                    )
                    submission = CreateSubmission(**fields)
                    trial = CreateSelfTest(**fields, stdin="")
                    with pytest.raises(ContestAccessDenied, match="contest_upsolving_disabled"):
                        await app.state.submissions.create(owner, submission)
                    with pytest.raises(ContestAccessDenied, match="contest_upsolving_disabled"):
                        await app.state.self_tests.create(owner, trial)
                    await operator.execute(
                        "UPDATE scheduled_contests SET allow_upsolving=true WHERE key='editor-cup'"
                    )
                    receipt = await app.state.submissions.create(owner, submission)
                    assert receipt.contest_key == "editor-cup" and receipt.upsolving
                    await app.state.self_tests.create(owner, trial)
                    assert (
                        await operator.fetchval("SELECT contest_key FROM self_tests")
                        == "editor-cup"
                    )
        finally:
            await operator.close()

    asyncio.run(exercise())
