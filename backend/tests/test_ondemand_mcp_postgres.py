"""Live Worker reads with provider transcripts for each supported wire protocol."""

import asyncio
import json
import secrets
from uuid import UUID, uuid4

import httpx
from conftest import connect
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_submission_create import setup_app

from kf_oj.contracts.submissions import CreateSubmission
from kf_oj.infra.responses_model import ResponsesLearningHint
from kf_oj.modules.learning.agent_worker import LearningWorker

_ROOT = "/api/v1/learning/agent"
_ORIGIN = "http://localhost:5173"
_ANSWER = "已读取本人的最新提交。"


def _provider_events(protocol, calls, number):
    identity = {"id": f"reply-{number}", "model": "fixture"}
    if protocol == "openai_responses":
        output = [
            {"type": "function_call", "name": name, "call_id": id_, "arguments": json.dumps(args)}
            for id_, name, args in calls
        ] or [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": _ANSWER}],
            }
        ]
        return [
            {
                "type": "response.completed",
                "response": {
                    **identity,
                    "object": "response",
                    "status": "completed",
                    "output": output,
                },
            }
        ]
    if protocol == "openai_chat":
        delta = (
            {
                "tool_calls": [
                    {
                        "index": index,
                        "id": id_,
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                    for index, (id_, name, args) in enumerate(calls)
                ]
            }
            if calls
            else {"content": _ANSWER}
        )
        return [
            {
                **identity,
                "object": "chat.completion.chunk",
                "choices": [
                    {
                        "index": 0,
                        "delta": delta,
                        "finish_reason": "tool_calls" if calls else "stop",
                    }
                ],
            }
        ]
    content = [
        {"type": "tool_use", "id": id_, "name": name, "input": args} for id_, name, args in calls
    ] or [{"type": "text", "text": _ANSWER}]
    events = [
        {"type": "message_start", "message": {**identity, "type": "message", "role": "assistant"}}
    ]
    for index, block in enumerate(content):
        events.extend(
            [
                {"type": "content_block_start", "index": index, "content_block": block},
                {"type": "content_block_stop", "index": index},
            ]
        )
    return events + [
        {"type": "message_delta", "delta": {"stop_reason": "tool_use" if calls else "end_turn"}},
        {"type": "message_stop"},
    ]


def _read_results(protocol, body):
    if protocol == "openai_responses":
        return {
            item["call_id"]: item["output"]
            for item in body["input"]
            if item.get("type") == "function_call_output"
        }
    if protocol == "openai_chat":
        return {
            message["tool_call_id"]: message["content"]
            for message in body["messages"]
            if message["role"] == "tool"
        }
    return {
        block["tool_use_id"]: block["content"]
        for message in body["messages"]
        if message["role"] == "user" and isinstance(message["content"], list)
        for block in message["content"]
        if block["type"] == "tool_result"
    }


def test_ondemand_mcp_fetches_fresh_owned_evidence_and_sanitizes_errors(
    postgres_url, tmp_path, monkeypatch
):
    original_client = httpx.AsyncClient

    async def exercise():
        app, engine, module = await setup_app(
            postgres_url, tmp_path, learning_review_mcp_enabled=True
        )
        monkeypatch.setattr(module, "build_engine", lambda _: engine)
        worker_engine = create_async_engine(postgres_url)

        @event.listens_for(worker_engine.sync_engine, "connect")
        def restrict_worker(connection, _):
            cursor = connection.cursor()
            cursor.execute("SET ROLE kf_oj_learning_worker")
            cursor.close()

        operator = await connect(postgres_url)
        try:
            async with (
                app.router.lifespan_context(app),
                original_client(
                    transport=httpx.ASGITransport(app),
                    base_url=_ORIGIN,
                    headers={"origin": _ORIGIN},
                ) as browser,
            ):
                password = secrets.token_urlsafe(24)
                owner = await app.state.identity.create_account("mcp_owner", password)
                other = await app.state.identity.create_account(
                    "mcp_other", secrets.token_urlsafe(24)
                )
                assert (
                    await browser.post(
                        "/api/v1/auth/login", json={"username": "mcp_owner", "password": password}
                    )
                ).status_code == 200
                browser.headers["x-csrf-token"] = browser.cookies["kf_csrf"]
                version = await app.state.problems.import_directory(tmp_path / "import")
                training = uuid4()
                await operator.execute(
                    "INSERT INTO learning_plans "
                    "(id, owner_id, idempotency_key, request_digest, title, "
                    "rule_version, parameters) "
                    "VALUES ($1, $2, $3, $4, 'Practice', 'fixture', '{}')",
                    training,
                    owner.account_id,
                    uuid4(),
                    "0" * 64,
                )
                await operator.execute(
                    "INSERT INTO learning_plan_items (id, plan_id, position, problem_id, "
                    "version_id, snapshot) SELECT $1, $2, 0, problem_id, id, "
                    "jsonb_build_object('title', title) FROM problem_versions WHERE id = $3",
                    uuid4(),
                    training,
                    version,
                )

                async def submit(actor, source):
                    return await app.state.submissions.create(
                        actor,
                        CreateSubmission(
                            problem_version_id=version,
                            language="c17",
                            source=source,
                            idempotency_key=uuid4(),
                        ),
                    )

                await submit(owner, "int main(void) { return 0; }")
                foreign = await submit(other, "// FOREIGN_SECRET\nint main(void) { return 1; }")
                created = await browser.post(f"{_ROOT}/sessions", json={"purpose": "guided_help"})
                session = created.json()["session_id"]
                worker_sessions = async_sessionmaker(worker_engine, expire_on_commit=False)

                async def read_source(reference):
                    store = app.state.submission_queries.artifacts.store
                    return await asyncio.to_thread(store.read, reference)

                for protocol in ("openai_responses", "openai_chat", "anthropic_messages"):
                    received = 0
                    fresh_id = None

                    async def provider(request, protocol=protocol):
                        nonlocal received, fresh_id
                        received += 1
                        body = json.loads(request.content)
                        assert "FOREIGN_SECRET" not in request.content.decode()
                        if received == 1:
                            assert all(
                                field not in request.content
                                for field in (
                                    b"submission_summary",
                                    b"problem_statement",
                                    b"BEGIN_SOURCE",
                                )
                            )
                            definitions = body["tools"]
                            latest = next(
                                tool.get("function", tool)
                                for tool in definitions
                                if tool.get("function", tool)["name"] == "latest_submissions"
                            )
                            schema = latest.get("parameters") or latest["input_schema"]
                            assert schema["properties"]["limit"]["default"] == 5
                            fresh = await submit(
                                owner, "// BEGIN_SOURCE\n" + '汉\\\t"\n' * 5000 + "// END_SOURCE\n"
                            )
                            fresh_id = str(fresh.submission_id)
                            calls = [
                                ("latest", "latest_submissions", {"limit": 1}),
                                (
                                    "statement",
                                    "problem_detail",
                                    {"problem_version_id": str(version)},
                                ),
                                ("samples", "problem_samples", {}),
                                ("note", "problem_note", {}),
                                ("plan", "training_progress", {}),
                            ]
                        elif received == 2:
                            results = _read_results(protocol, body)
                            latest = json.loads(results["latest"])["submissions"]
                            assert [row["submission_id"] for row in latest] == [fresh_id]
                            assert latest[0]["state"] == "queued"
                            assert json.loads(results["statement"])["statement"]
                            assert json.loads(results["samples"])["samples"]
                            assert json.loads(results["note"]) == {"status": "empty"}
                            progress = json.loads(results["plan"])
                            assert progress["training_id"] == str(training)
                            assert (progress["completed_count"], progress["item_count"]) == (0, 1)
                            assert progress["remaining_problems"][0]["problem_version_id"] == str(
                                version
                            )
                            calls = [
                                ("own", "submission_detail", {"submission_id": fresh_id}),
                                (
                                    "foreign",
                                    "submission_detail",
                                    {"submission_id": str(foreign.submission_id)},
                                ),
                                ("invalid", "latest_submissions", {"limit": True}),
                                ("missing", "training_progress", {"training_id": str(uuid4())}),
                            ]
                        else:
                            results = _read_results(protocol, body)
                            detail = results["own"]
                            clipped = json.loads(detail)
                            assert (
                                len(detail.encode()) <= 16 * 1024 and clipped["truncated"] is True
                            )
                            assert (
                                "BEGIN_SOURCE" in clipped["head"]
                                and "END_SOURCE" in clipped["tail"]
                            )
                            assert json.loads(results["foreign"]) == {"status": "permission_denied"}
                            assert json.loads(results["invalid"]) == {"status": "invalid_arguments"}
                            assert json.loads(results["missing"]) == {"status": "not_found"}
                            calls = []
                        events = _provider_events(protocol, calls, received)
                        return httpx.Response(
                            200,
                            headers={"content-type": "text/event-stream"},
                            text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
                        )

                    monkeypatch.setattr(
                        httpx,
                        "AsyncClient",
                        lambda **kwargs: original_client(
                            transport=httpx.MockTransport(provider), **kwargs
                        ),
                    )
                    queued = await browser.post(
                        f"{_ROOT}/sessions/{session}/runs",
                        json={
                            "request_id": str(uuid4()),
                            "page_context": {
                                "path": "/problems/:id",
                                "page_type": "problem",
                                "problem_version_id": str(version),
                            },
                            "chat": {
                                "question": "核对我刚提交的代码和公开样例。",
                                "submission_lookup": "latest",
                            },
                        },
                    )
                    assert queued.status_code == 202, queued.text
                    worker = LearningWorker(
                        worker_sessions,
                        ResponsesLearningHint(
                            "https://provider.test/v1",
                            "fixture",
                            None,
                            protocol=protocol,
                            review_mcp=True,
                        ),
                        read_review_source=read_source,
                    )
                    assert await worker.run_once()
                    run_id = queued.json()["run_id"]
                    run = (await browser.get(f"{_ROOT}/runs/{run_id}")).json()
                    assert received == 3
                    assert run["result"]["model_hint"]["text"] == _ANSWER
                    assert run["result"]["model_hint"]["review_resources"] == [
                        "latest_submissions",
                        "problem_detail",
                        "problem_samples",
                        "training_progress",
                        "submission_detail",
                    ]
                    assert (
                        await operator.fetchval(
                            "SELECT provider_requests FROM learning_agent_model_attempts "
                            "WHERE run_id=$1",
                            UUID(run_id),
                        )
                        == 3
                    )
        finally:
            await operator.close()
            await worker_engine.dispose()

    asyncio.run(exercise())


def test_follow_up_explains_problem_found_through_latest_submission(
    postgres_url, tmp_path, monkeypatch
):
    client_type = httpx.AsyncClient
    protocol = "openai_responses"

    async def exercise():
        app, engine, module = await setup_app(
            postgres_url, tmp_path, learning_review_mcp_enabled=True
        )
        monkeypatch.setattr(module, "build_engine", lambda _: engine)
        worker_engine = create_async_engine(postgres_url)

        @event.listens_for(worker_engine.sync_engine, "connect")
        def restrict_worker(connection, _):
            cursor = connection.cursor()
            cursor.execute("SET ROLE kf_oj_learning_worker")
            cursor.close()

        try:
            async with (
                app.router.lifespan_context(app),
                client_type(
                    transport=httpx.ASGITransport(app),
                    base_url=_ORIGIN,
                    headers={"origin": _ORIGIN},
                ) as browser,
            ):
                password = secrets.token_urlsafe(24)
                owner = await app.state.identity.create_account("sticky_context_owner", password)
                login = await browser.post(
                    "/api/v1/auth/login",
                    json={"username": "sticky_context_owner", "password": password},
                )
                assert login.status_code == 200
                browser.headers["x-csrf-token"] = browser.cookies["kf_csrf"]
                version = await app.state.problems.import_directory(tmp_path / "import")
                submission = await app.state.submissions.create(
                    owner,
                    CreateSubmission(
                        problem_version_id=version,
                        language="c17",
                        source="int main(void) { return 0; }",
                        idempotency_key=uuid4(),
                    ),
                )
                created = await browser.post(f"{_ROOT}/sessions", json={"purpose": "guided_help"})
                assert created.status_code == 201
                session_id = created.json()["session_id"]

                async def ask(question, *, lookup=None, previous=None):
                    calls = 0
                    facts = {}
                    resource = "latest_submissions" if lookup else "problem_detail"

                    def provider(request):
                        nonlocal calls, facts
                        calls += 1
                        body = json.loads(request.content)
                        if calls == 1:
                            facts = json.loads(body["input"])
                            tools = [("read", resource, {"limit": 1} if lookup else {})]
                        else:
                            result = json.loads(_read_results(protocol, body)["read"])
                            if lookup:
                                latest = result["submissions"][0]
                                assert latest["submission_id"] == str(submission.submission_id)
                                assert latest["problem_version_id"] == str(version)
                            else:
                                assert result["problem_version_id"] == str(version), result
                                assert result["statement"] == "Public statement only"
                                assert facts["question"] == question
                                assert facts["active_context"] == {
                                    "problem_version_id": str(version),
                                    "submission_id": str(submission.submission_id),
                                    "problem_slug": "fixture-problem",
                                    "problem_title": "Synthetic problem",
                                }
                            tools = []
                        events = _provider_events(protocol, tools, calls)
                        return httpx.Response(
                            200,
                            headers={"content-type": "text/event-stream"},
                            text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
                        )

                    monkeypatch.setattr(
                        httpx,
                        "AsyncClient",
                        lambda **kwargs: client_type(
                            transport=httpx.MockTransport(provider), **kwargs
                        ),
                    )
                    queued = await browser.post(
                        f"{_ROOT}/sessions/{session_id}/runs",
                        json={
                            "request_id": str(uuid4()),
                            "page_context": {"path": "/agent", "page_type": "assistant"},
                            "chat": {
                                "question": question,
                                "submission_lookup": lookup,
                                "previous_run_id": previous,
                            },
                        },
                    )
                    assert queued.status_code == 202, queued.text
                    worker = LearningWorker(
                        async_sessionmaker(worker_engine, expire_on_commit=False),
                        ResponsesLearningHint(
                            "https://provider.test/v1", "fixture", None, review_mcp=True
                        ),
                    )
                    assert await worker.run_once()
                    run_id = queued.json()["run_id"]
                    run = (await browser.get(f"{_ROOT}/runs/{run_id}")).json()
                    assert calls == 2
                    assert run["result"]["model_hint"]["review_resources"] == [resource]
                    return run_id

                first = await ask("看看我最新的提交。", lookup="latest")
                await ask("解释题目意思", previous=first)
        finally:
            await worker_engine.dispose()

    asyncio.run(exercise())
