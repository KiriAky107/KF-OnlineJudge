"""Process one claimed learning job at a time."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress

import asyncpg
import httpx
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kf_oj.contracts.diagnostic_batch import RegisteredBatchOffer
from kf_oj.contracts.learning_model import ModelHintUnavailable
from kf_oj.modules.identity.public import Principal, accepted_session_access
from kf_oj.modules.learning.agent_application import AgentLearning
from kf_oj.modules.learning.agent_model_budget import DEFAULT_MODEL_LIMITS, AgentModelLimits
from kf_oj.modules.learning.agent_queue import AgentLease, AgentQueue
from kf_oj.modules.learning.agent_store import PostgresAgentStorage
from kf_oj.modules.learning.hint_policy import DEFAULT_HINT_POLICY, HintPolicy
from kf_oj.modules.skills.public import load_builtin_skills
from kf_oj.modules.submissions.public import ReviewSourceReader
from kf_oj.runtime.model import LearningHintModel
from kf_oj.runtime.storage import AgentRecordConflict

logger = logging.getLogger("kf_oj.learning")
RENEW_INTERVAL = 5
_DEPENDENCY_ERRORS = (
    TimeoutError,
    ConnectionError,
    PoolTimeout,
    DBAPIError,
    asyncpg.PostgresError,
    httpx.TimeoutException,
    httpx.NetworkError,
    ModelHintUnavailable,
)


def _recoverable(error: Exception) -> bool:
    if isinstance(error, ModelHintUnavailable):
        return error.code in {"model_timeout", "model_unavailable", "model_rate_limited"}
    if isinstance(error, DBAPIError):
        if error.connection_invalidated:
            return True
        error = error.orig
    if isinstance(error, (ConnectionError, TimeoutError, PoolTimeout, httpx.TransportError)):
        return True
    return getattr(error, "sqlstate", None) in {
        "08000",
        "08001",
        "08003",
        "08006",
        "08007",  # connection failures
        "40001",
        "40P01",
        "53300",  # serialization, deadlock, connection limit
        "55P03",
        "57014",  # lock or statement timeout
        "57P01",
        "57P02",
        "57P03",  # server restart
    }


class LearningWorker:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        model: LearningHintModel | None = None,
        *,
        model_provider: Callable[[], Awaitable[LearningHintModel | None]] | None = None,
        model_limits: AgentModelLimits = DEFAULT_MODEL_LIMITS,
        hint_policy: HintPolicy = DEFAULT_HINT_POLICY,
        review_batch_offers: tuple[RegisteredBatchOffer, ...] = (),
        read_review_source: ReviewSourceReader | None = None,
    ) -> None:
        self._sessions = sessions
        self._model = model
        self._model_provider = model_provider
        self._model_limits = model_limits
        self._hint_policy = hint_policy
        self._review_batch_offers = review_batch_offers
        self._read_review_source = read_review_source
        self._queue = AgentQueue(sessions)
        self._catalog = load_builtin_skills()

    async def _execute(self, lease: AgentLease) -> None:
        try:
            model = await self._model_provider() if self._model_provider else self._model
        except _DEPENDENCY_ERRORS as error:
            if not _recoverable(error):
                raise
            # No workflow or model call has started. Both transitions fence revision and lease.
            logger.warning("learning_model_provider_unavailable")
            async with self._sessions.begin() as db:
                if await self._queue.defer(db, lease.run) is None:
                    await PostgresAgentStorage(self._sessions, lease.owner_id).finish_execution(
                        db, lease.run, failure_code="learning_attempts_exhausted"
                    )
            return
        identity = accepted_session_access(lease.owner_id, lease.receipt)
        actor = Principal(
            lease.owner_id, "", authorization_version=lease.receipt.authorization_version
        )
        learning = AgentLearning(
            self._sessions,
            identity,
            self._catalog,
            model=model,
            model_limits=self._model_limits,
            hint_policy=self._hint_policy,
            claim=lease.run,
            review_batch_offers=self._review_batch_offers,
            read_review_source=self._read_review_source,
        )
        await learning.execute_claimed(actor, lease.run.run_id, lease.run.revision)

    async def run_once(self) -> bool:
        try:
            lease = await self._queue.claim()
            if lease is None:
                return False
            await self._process(lease)
            return True
        except _DEPENDENCY_ERRORS as error:
            if not _recoverable(error):
                raise
            # Claim, renewal or execution outcome is unknown. Never release or requeue it
            # here. Back off in the consumer and let the original lease expire.
            logger.warning("learning_dependency_unavailable")
            return False

    async def _process(self, lease: AgentLease) -> None:
        running = asyncio.create_task(self._execute(lease))
        try:
            while True:
                finished, _ = await asyncio.wait({running}, timeout=RENEW_INTERVAL)
                if finished:
                    await running
                    return
                if not await self._queue.renew(lease):
                    running.cancel()
                    with suppress(asyncio.CancelledError, AgentRecordConflict):
                        await running
                    await self._queue.acknowledge_cancelled(lease)
                    return
        except AgentRecordConflict:
            await self._queue.acknowledge_cancelled(lease)
        finally:
            if not running.done():
                running.cancel()
                with suppress(asyncio.CancelledError, AgentRecordConflict):
                    await running
            elif not running.cancelled():
                # Renewal can fail just as execution finishes. Consume any concurrent error
                # so the event loop cannot log an unsanitized task exception.
                running.exception()
