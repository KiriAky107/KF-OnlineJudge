"""Exercise learning run claim fencing and cancellation using real transactions."""

import asyncio
import secrets
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_submission_create import setup_app

from kf_oj.contracts.agent_learning import AgentLearningInput
from kf_oj.contracts.agent_runtime import AgentPurpose, AgentStep, RunState
from kf_oj.contracts.learning_model import LearningChatRequest
from kf_oj.modules.learning.agent_application import AgentLearning
from kf_oj.modules.learning.agent_queue import AgentQueue
from kf_oj.modules.learning.agent_store import PostgresAgentStorage
from kf_oj.modules.learning.agent_worker import LearningWorker
from kf_oj.modules.learning.public import SUBMISSION_HISTORY, agent_storage
from kf_oj.modules.submissions import public as submissions
from kf_oj.runtime.storage import AgentRecordConflict, AgentRecordUnavailable


def test_real_claim_recovery_and_cancellation_fence(postgres_url, tmp_path, monkeypatch, capsys):
    async def exercise():
        app, engine, mod = await setup_app(postgres_url, tmp_path)
        monkeypatch.setattr(mod, "build_engine", lambda _: engine)
        admin = create_async_engine(postgres_url)
        worker_engine = create_async_engine(postgres_url)

        @event.listens_for(worker_engine.sync_engine, "connect")
        def restrict_worker_role(connection, _):
            cursor = connection.cursor()
            cursor.execute("SET ROLE kf_oj_learning_worker")
            cursor.close()

        worker_sessions = async_sessionmaker(worker_engine, expire_on_commit=False)
        try:
            async with app.router.lifespan_context(app):
                identity = app.state.identity
                sessions = app.state.sessions
                learning = AgentLearning(sessions, identity)
                queue = AgentQueue(worker_sessions)
                parallel = AgentQueue(worker_sessions)

                async def actor(name):
                    password = secrets.token_urlsafe(24)
                    await identity.create_account(name, password)
                    return (await identity.login(name, password, peer="learning-queue")).principal

                owner = await actor("queue_owner")
                foreign = await actor("queue_other")
                storage = agent_storage(sessions, owner)
                worker_storage = agent_storage(worker_sessions, owner)
                purpose = AgentPurpose.SUBMISSION_REVIEW
                skill = learning.catalog.list_versions(purpose)[0]
                await learning.skills.configure(
                    owner,
                    skill.version_id,
                    parameters=b"{}",
                    enabled=True,
                    authorized_tools=frozenset({SUBMISSION_HISTORY}),
                )
                session = await learning.create_session(owner, purpose)

                async def enqueue():
                    return (
                        await learning.prepare(
                            owner,
                            session.session_id,
                            uuid4(),
                            skill.version_id,
                            AgentLearningInput(),
                        )
                    ).run.run_id

                pending = await enqueue()
                with pytest.raises(AgentRecordUnavailable):
                    await learning.cancel(foreign, pending)
                assert (await learning.cancel(owner, pending)).run.state == RunState.CANCELLED
                assert await queue.claim() is None

                deferred_id = await enqueue()
                active = await queue.claim()
                assert active is not None and active.run.run_id == deferred_id
                async with worker_sessions.begin() as db:
                    deferred = await queue.defer(db, active.run)
                assert deferred is not None and deferred.state == RunState.RETRY_WAIT
                assert await queue.claim() is None
                async with admin.begin() as db:
                    await db.execute(
                        text(
                            "UPDATE learning_agent_tasks SET available_at=clock_timestamp() "
                            "WHERE run_id=:run"
                        ),
                        {"run": deferred_id},
                    )
                retried = await queue.claim()
                assert retried is not None and retried.attempt == 2
                cancelled = await learning.cancel(owner, deferred_id)
                assert cancelled.run.state == RunState.CANCEL_REQUESTED
                assert await queue.acknowledge_cancelled(retried)

                run_id = await enqueue()
                claimed = await asyncio.gather(queue.claim(), parallel.claim())
                (lease,) = [claim for claim in claimed if claim is not None]
                assert lease.run.run_id == run_id and lease.attempt == 1
                assert await queue.renew(lease)
                async with admin.begin() as db:
                    await db.execute(
                        text(
                            "UPDATE learning_agent_tasks SET lease_expires_at=clock_timestamp()"
                            "-interval '1 second' WHERE run_id=:run"
                        ),
                        {"run": run_id},
                    )
                assert not await queue.renew(lease)
                step = AgentStep(
                    step_id=uuid4(),
                    run_id=run_id,
                    sequence=1,
                    kind="tool",
                    invocation_version="submission_history-v1",
                    arguments_digest="b" * 64,
                    state="running",
                )
                with pytest.raises(AgentRecordConflict, match="lease expired"):
                    await worker_storage.record_step(step, lease.run.revision)
                replacement = await parallel.claim()
                assert replacement is not None and replacement.attempt == 2
                assert replacement.run.revision > lease.run.revision
                with pytest.raises(AgentRecordConflict):
                    await learning.execute_claimed(owner, run_id, lease.run.revision)
                await worker_storage.record_step(step, replacement.run.revision)

                assert (await learning.cancel(owner, run_id)).run.state == RunState.CANCEL_REQUESTED
                assert not await parallel.renew(replacement)
                assert not await queue.acknowledge_cancelled(lease)
                assert await parallel.acknowledge_cancelled(replacement)
                outcome = await learning.execution(owner, run_id)
                assert outcome.run.state == RunState.CANCELLED and outcome.result is None
                assert (await storage.get_step(run_id, 1)).state == "cancelled"
                assert (await learning.cancel(owner, run_id)) == outcome
                assert await queue.claim() is None

                cancelled_id = await enqueue()
                reading = asyncio.Event()
                resume_read = asyncio.Event()
                original_input = PostgresAgentStorage.workflow_input

                async def delayed_input(store, running):
                    if running.run_id == cancelled_id:
                        reading.set()
                        await resume_read.wait()
                    return await original_input(store, running)

                monkeypatch.setattr(PostgresAgentStorage, "workflow_input", delayed_input)
                worker = LearningWorker(worker_sessions)
                executing = asyncio.create_task(worker.run_once())
                try:
                    await asyncio.wait_for(reading.wait(), timeout=3)
                    cancellation = await learning.cancel(owner, cancelled_id)
                    assert cancellation.run.state == RunState.CANCEL_REQUESTED
                finally:
                    resume_read.set()
                    assert await executing
                closed = await learning.execution(owner, cancelled_id)
                assert closed.run.state == RunState.CANCELLED and closed.result is None

                faulted_id = await enqueue()

                async def failed_history(*args, **kwargs):
                    raise RuntimeError("controlled history adapter failure")

                with monkeypatch.context() as faults:
                    faults.setattr(submissions, "learning_records", failed_history)
                    assert await worker.run_once()
                faulted = await learning.execution(owner, faulted_id)
                assert faulted.run.state == RunState.FAILED and faulted.result is None
                assert faulted.failure_code == "tool_execution_failed"
                step = await storage.get_step(faulted_id, 1)
                assert step.state == "failed" and step.error_code == "tool_execution_failed"

                timed_out_id = await enqueue()

                async def timed_out_history(*args, **kwargs):
                    raise TimeoutError("controlled history deadline")

                with monkeypatch.context() as faults:
                    faults.setattr(submissions, "learning_records", timed_out_history)
                    for attempt in (1, 2):
                        assert await worker.run_once()
                        delayed = await learning.execution(owner, timed_out_id)
                        assert delayed.run.state == RunState.RETRY_WAIT
                        expired_step = await storage.get_step(timed_out_id, attempt)
                        assert expired_step.error_code == "tool_timeout"
                        async with admin.begin() as db:
                            await db.execute(
                                text(
                                    "UPDATE learning_agent_tasks "
                                    "SET available_at=clock_timestamp() "
                                    "WHERE run_id=:run"
                                ),
                                {"run": timed_out_id},
                            )
                    assert await worker.run_once()
                exhausted = await learning.execution(owner, timed_out_id)
                assert exhausted.run.state == RunState.FAILED and exhausted.result is None
                assert exhausted.failure_code == "tool_timeout"

                # Before execution a provider outage can safely use the normal retry budget.
                provider_id = await enqueue()

                async def unavailable():
                    raise TimeoutError("private-provider-sentinel")

                recovering = LearningWorker(worker_sessions, model_provider=unavailable)
                for _ in range(2):
                    assert await recovering.run_once()
                    assert (
                        await learning.execution(owner, provider_id)
                    ).run.state == RunState.RETRY_WAIT
                    assert await queue.claim() is None
                    async with admin.begin() as db:
                        await db.execute(
                            text(
                                "UPDATE learning_agent_tasks SET available_at=clock_timestamp() "
                                "WHERE run_id=:run"
                            ),
                            {"run": provider_id},
                        )
                assert await recovering.run_once()
                failed = await learning.execution(owner, provider_id)
                assert failed.run.state == RunState.FAILED
                assert failed.failure_code == "learning_attempts_exhausted"

                # During execution the outcome is unknown: stop the task and keep the lease.
                interrupted_id = await enqueue()
                interrupted = asyncio.Event()

                async def blocked_provider():
                    try:
                        await asyncio.Event().wait()
                    finally:
                        interrupted.set()

                async def failed_renew(*args):
                    raise ConnectionResetError("private-renewal-sentinel")

                with monkeypatch.context() as faults:
                    faults.setattr("kf_oj.modules.learning.agent_worker.RENEW_INTERVAL", 0)
                    faults.setattr(AgentQueue, "renew", failed_renew)
                    interrupted_worker = LearningWorker(
                        worker_sessions, model_provider=blocked_provider
                    )
                    assert not await interrupted_worker.run_once()
                assert interrupted.is_set() and await queue.claim() is None
                assert (
                    await learning.execution(owner, interrupted_id)
                ).run.state == RunState.RUNNING
                logs = capsys.readouterr().err
                assert "learning_model_provider_unavailable" in logs
                assert "learning_dependency_unavailable" in logs
                assert "private-provider-sentinel" not in logs
                assert "private-renewal-sentinel" not in logs

                following = await learning.create_session(owner, AgentPurpose.GUIDED_HELP)
                next_run = await learning.prepare(
                    owner,
                    following.session_id,
                    uuid4(),
                    None,
                    AgentLearningInput(chat=LearningChatRequest(question="如何验证最小输入？")),
                )
                assert await worker.run_once()
                handled = await learning.execution(owner, next_run.run.run_id)
                assert handled.run.state == RunState.SUCCEEDED and handled.result is not None
        finally:
            await worker_engine.dispose()
            await admin.dispose()

    asyncio.run(exercise())
