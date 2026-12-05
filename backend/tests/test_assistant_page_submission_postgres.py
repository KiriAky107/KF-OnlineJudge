"""Carry the page and the latest owned evidence from the API to each model protocol."""

import asyncio
import json
import secrets
from pathlib import Path
from uuid import uuid4

import httpx
from conftest import connect
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_problems import import_fixture
from test_submission_create import setup_app

from kf_oj.contracts.submissions import CreateSubmission
from kf_oj.infra.responses_model import ResponsesLearningHint
from kf_oj.modules.learning.agent_worker import LearningWorker

ROOT = "/api/v1/learning/agent"
ORIGIN = "http://localhost:5173"


def test_page_context_with_latest_owned_submission(postgres_url, tmp_path, monkeypatch):
    requests = []
    answer = "已读取本人的提交摘要。"
    message = {"role": "assistant", "content": answer}

    def provider(request):
        assert b"private-source-marker" not in request.content
        assert b"private-compiler-marker" not in request.content
        body = json.loads(request.content)
        identity = {"id": "answer-1", "model": "fixture"}
        if request.url.path.endswith("/responses"):
            requests.append(json.loads(body["input"]))
            return httpx.Response(
                200,
                json=identity
                | {
                    "object": "response",
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            **message,
                            "content": [{"type": "output_text", "text": answer}],
                        }
                    ],
                },
            )
        requests.append(json.loads(body["messages"][-1]["content"]))
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json=identity
                | {
                    "object": "chat.completion",
                    "choices": [{"message": message, "finish_reason": "stop"}],
                },
            )
        assert request.url.path.endswith("/messages")
        return httpx.Response(
            200,
            json=identity
            | {
                "type": "message",
                "role": "assistant",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": answer}],
            },
        )

    async def exercise():
        app, engine, module = await setup_app(postgres_url, tmp_path)
        monkeypatch.setattr(module, "build_engine", lambda _: engine)
        worker_engine = create_async_engine(postgres_url)

        @event.listens_for(worker_engine.sync_engine, "connect")
        def restrict_worker(connection, _):
            cursor = connection.cursor()
            cursor.execute("SET ROLE kf_oj_learning_worker")
            cursor.close()

        client_type = httpx.AsyncClient
        operator = await connect(postgres_url)
        try:
            async with (
                app.router.lifespan_context(app),
                client_type(
                    transport=httpx.ASGITransport(app), base_url=ORIGIN, headers={"origin": ORIGIN}
                ) as browser,
            ):
                monkeypatch.setattr(
                    httpx,
                    "AsyncClient",
                    lambda **kwargs: client_type(transport=httpx.MockTransport(provider), **kwargs),
                )
                password = secrets.token_urlsafe(24)
                owner = await app.state.identity.create_account("assistant_page_owner", password)
                foreign = await app.state.identity.create_account(
                    "assistant_page_other", secrets.token_urlsafe(24)
                )
                login = await browser.post(
                    "/api/v1/auth/login",
                    json={"username": "assistant_page_owner", "password": password},
                )
                assert login.status_code == 200
                browser.headers["x-csrf-token"] = browser.cookies["kf_csrf"]
                version = await app.state.problems.import_directory(tmp_path / "import")
                import_fixture(tmp_path / "alternate", slug="other-assistant-problem")
                alternate = await app.state.problems.import_directory(tmp_path / "alternate")

                async def submit(actor, problem):
                    return await app.state.submissions.create(
                        actor,
                        CreateSubmission(
                            problem_version_id=problem,
                            language="c17",
                            source="// private-source-marker\nint main(void) { return 0; }\n",
                            idempotency_key=uuid4(),
                        ),
                    )

                earlier = await submit(owner, version)
                latest_for_problem = await submit(owner, version)
                latest_globally = await submit(owner, alternate)
                someone_elses = await submit(foreign, version)
                fixture = (
                    Path(__file__).parents[2] / "tests/fixtures/contracts/judge-result.valid.json"
                )
                report = json.loads(fixture.read_text())
                report["binding"]["evaluation_id"] = str(latest_for_problem.evaluation_id)
                report["compilation"]["diagnostics"] = (
                    "main.c:2:5: warning: private-compiler-marker"
                )
                await operator.execute(
                    "UPDATE evaluations SET state='finished', verdict='accepted', "
                    "final_report=$2::jsonb WHERE id=$1",
                    latest_for_problem.evaluation_id,
                    json.dumps(report),
                )
                created = await browser.post(f"{ROOT}/sessions", json={"purpose": "guided_help"})
                assert created.status_code == 201
                session_id = created.json()["session_id"]
                worker_sessions = async_sessionmaker(worker_engine, expire_on_commit=False)

                async def ask(
                    protocol, path, kind, *, problem=None, submission=None, lookup="latest"
                ):
                    page = {"path": path, "page_type": kind}
                    if problem is not None:
                        page["problem_version_id"] = str(problem)
                    if submission is not None:
                        page["submission_id"] = str(submission)
                    queued = await browser.post(
                        f"{ROOT}/sessions/{session_id}/runs",
                        json={
                            "request_id": str(uuid4()),
                            "page_context": page,
                            "chat": {
                                "question": "看看我最新的提交结果。",
                                "problem_version_id": str(problem) if problem else None,
                                "submission_lookup": lookup,
                            },
                        },
                    )
                    assert queued.status_code == 202, queued.text
                    base = (
                        "https://api.deepseek.com"
                        if protocol == "openai_chat"
                        else "https://provider.test/v1"
                    )
                    worker = LearningWorker(
                        worker_sessions,
                        ResponsesLearningHint(base, "fixture", None, protocol=protocol),
                    )
                    assert await worker.run_once()
                    run = await browser.get(f"{ROOT}/runs/{queued.json()['run_id']}")
                    assert run.json()["result"]["model_hint"]["text"] == answer
                    facts = requests[-1]
                    assert facts["page_context"]["path"] == path
                    assert facts["page_context"]["page_type"] == kind
                    return facts

                problem_facts = await ask(
                    "openai_responses", "/problems/:id", "problem", problem=version
                )
                submission_facts = await ask(
                    "openai_chat",
                    "/submissions/:id",
                    "submission",
                    submission=earlier.submission_id,
                )
                for facts in (problem_facts, submission_facts):
                    assert facts["page_context"]["problem_version_id"] == str(version)
                    assert facts["submission_lookup_status"] == "available"
                    summary = facts["submission_summary"]
                    assert summary["submission_id"] == str(latest_for_problem.submission_id)
                    assert (summary["language"], summary["state"], summary["verdict"]) == (
                        "c17",
                        "finished",
                        "accepted",
                    )
                    assert summary["source_lines"] == 2
                    assert summary["compilation_status"] == "succeeded"
                    assert summary["compiler_locations"][0]["line"] == 2
                    assert summary["cpu_time_us"] == report["run_cpu_time_us"]

                general = await ask("anthropic_messages", "/agent", "assistant")
                assert general["submission_summary"]["submission_id"] == str(
                    latest_globally.submission_id
                )
                assert general["submission_summary"]["state"] == "queued"

                denied = await ask(
                    "openai_chat",
                    "/submissions/:id",
                    "submission",
                    submission=someone_elses.submission_id,
                    lookup="current",
                )
                assert denied["submission_lookup_status"] == "unavailable"
                assert "submission_summary" not in denied
                assert "submission_id" not in denied["page_context"]

                blocked_body = {
                    "request_id": str(uuid4()),
                    "page_context": {"path": "/agent", "page_type": "assistant"},
                    "chat": {"question": "看看我最新提交。", "submission_lookup": "latest"},
                }
                route = f"{ROOT}/sessions/{session_id}/runs"
                queued = await browser.post(route, json=blocked_body)
                assert queued.status_code == 202
                await operator.execute(
                    "INSERT INTO scheduled_contests (key,title,starts_at,ends_at) "
                    "VALUES ('assistant-fixture','Fixture',now()-interval '1 minute',"
                    "now()+interval '1 minute')"
                )
                await operator.execute(
                    "INSERT INTO contest_entrants (account_id,contest_key) "
                    "VALUES ($1,'assistant-fixture')",
                    owner.account_id,
                )
                assert (await browser.post(route, json=blocked_body)).status_code == 403
                calls_before_contest = len(requests)
                worker = LearningWorker(
                    worker_sessions,
                    ResponsesLearningHint("https://provider.test/v1", "fixture", None),
                )
                assert await worker.run_once()
                assert len(requests) == calls_before_contest
                await operator.execute(
                    "DELETE FROM contest_entrants WHERE account_id=$1", owner.account_id
                )
                blocked = await browser.get(f"{ROOT}/runs/{queued.json()['run_id']}")
                assert blocked.json()["failure_code"] == "contest_in_progress"
        finally:
            await operator.close()
            await worker_engine.dispose()

    asyncio.run(exercise())
