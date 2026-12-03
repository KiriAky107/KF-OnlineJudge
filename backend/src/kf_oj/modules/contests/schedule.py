"""Publish contest windows and allow authenticated accounts to confirm participation."""

from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from kf_oj.contracts.contests import (
    ContestEditorPolicy,
    ContestPolicyDetail,
    ContestSchedule,
    PublishContest,
)
from kf_oj.contracts.contests import ContestEditorProblem as PublicEditorProblem
from kf_oj.modules.contests.models import ContestEditorProblem, ContestEntrant, ScheduledContest
from kf_oj.modules.identity.public import AdministrationPort, Principal
from kf_oj.modules.problems.public import editor_problem_titles


class ScheduleUnavailable(LookupError):
    pass


class ScheduleConflict(ValueError):
    pass


class ContestSchedules:
    def __init__(self, sessions: async_sessionmaker, identity: AdministrationPort) -> None:
        self.sessions = sessions
        self.identity = identity

    async def list(self, status=None) -> tuple[ContestSchedule, ...]:
        async with self.sessions() as db:
            query = select(ScheduledContest)
            now = datetime.now(UTC)
            if status == "upcoming":
                query = query.where(ScheduledContest.starts_at > now)
            elif status == "running":
                query = query.where(
                    ScheduledContest.starts_at <= now, ScheduledContest.ends_at > now
                )
            elif status == "ended":
                query = query.where(ScheduledContest.ends_at <= now)
            rows = await db.scalars(
                query.order_by(ScheduledContest.starts_at.desc(), ScheduledContest.key).limit(100)
            )
            return tuple(ContestSchedule.model_validate(row, from_attributes=True) for row in rows)

    async def detail(self, key: str) -> ContestSchedule:
        async with self.sessions() as db:
            row = await db.get(ScheduledContest, key)
            if row is None:
                raise ScheduleUnavailable
            return ContestSchedule.model_validate(row, from_attributes=True)

    async def editor_policy(
        self, principal: Principal, key: str, policy: ContestEditorPolicy | None = None
    ) -> ContestEditorPolicy:
        async with self.sessions.begin() as db:
            await self.identity.require_administrator(db, principal)
            contest = await db.get(ScheduledContest, key, with_for_update=policy is not None)
            if contest is None:
                raise ScheduleUnavailable
            versions = await self._editor_versions(db, key)
            if policy is None:
                return ContestPolicyDetail(
                    titles=await editor_problem_titles(db, versions, contest=True),
                    semantic_completion_enabled=contest.semantic_completion_enabled,
                    agent_disabled=contest.agent_disabled,
                    discussion_disabled=contest.discussion_disabled,
                    version_ids=versions,
                )
            if policy.version_ids != versions:
                if contest.starts_at <= datetime.now(UTC):
                    raise ScheduleConflict("contest problems are fixed once the contest starts")
                await self._set_problems(db, key, policy.version_ids)
            for flag in ("agent_disabled", "discussion_disabled"):
                if flag in policy.model_fields_set:
                    setattr(contest, flag, getattr(policy, flag))
            contest.semantic_completion_enabled = policy.semantic_completion_enabled
            return policy.model_copy(
                update={
                    "agent_disabled": contest.agent_disabled,
                    "discussion_disabled": contest.discussion_disabled,
                }
            )

    @staticmethod
    async def _set_problems(db, key, versions):
        if len(await editor_problem_titles(db, versions, contest=True)) != len(versions):
            raise ScheduleConflict("contest problems must be published and visible to contestants")
        await db.execute(
            delete(ContestEditorProblem).where(ContestEditorProblem.contest_key == key)
        )
        db.add_all(
            ContestEditorProblem(contest_key=key, version_id=v, position=i)
            for i, v in enumerate(versions)
        )

    async def editor_problems(
        self, principal: Principal, key: str
    ) -> tuple[PublicEditorProblem, ...]:
        async with self.sessions.begin() as db:
            await self.identity.require_active_session(db, principal)
            contest = await db.get(ScheduledContest, key)
            if contest is None or contest.starts_at > datetime.now(UTC):
                return ()
            if await db.get(ContestEntrant, (principal.account_id, key)) is None:
                return ()
            versions = await self._editor_versions(db, key)
            titles = await editor_problem_titles(db, versions, contest=True)
            return tuple(
                PublicEditorProblem(label=chr(65 + i), version_id=v, title=titles[v])
                for i, v in enumerate(versions)
                if v in titles
            )

    @staticmethod
    async def _editor_versions(db, key):
        return tuple(
            await db.scalars(
                select(ContestEditorProblem.version_id)
                .where(ContestEditorProblem.contest_key == key)
                .order_by(ContestEditorProblem.position)
            )
        )

    async def publish(self, principal: Principal, body: PublishContest) -> ContestSchedule:
        async with self.sessions.begin() as db:
            await self.identity.require_administrator(db, principal)
            if body.key in {"agent-access", "my-rating"}:
                raise ScheduleConflict("contest key is reserved")
            if body.ends_at <= datetime.now(UTC):
                raise ScheduleConflict("contest has already ended")
            values = body.model_dump(exclude={"version_ids"})
            values["title"] = body.title.strip()
            created = await db.scalar(
                insert(ScheduledContest)
                .values(**values)
                .on_conflict_do_nothing()
                .returning(ScheduledContest.key)
            )
            if created is None:
                raise ScheduleConflict("contest key already exists")
            if body.version_ids:
                await self._set_problems(db, body.key, body.version_ids)
            return ContestSchedule.model_validate(values)

    async def registration(self, principal: Principal, key: str, *, confirm=False) -> bool:
        async with self.sessions.begin() as db:
            await self.identity.require_active_session(db, principal)
            contest = await db.get(ScheduledContest, key)
            if contest is None:
                raise ScheduleUnavailable
            existing = await db.get(ContestEntrant, (principal.account_id, key))
            if existing is not None:
                return True
            if not confirm:
                return False
            if contest.ends_at <= datetime.now(UTC):
                raise ScheduleConflict("contest has already ended")
            await db.execute(
                insert(ContestEntrant)
                .values(account_id=principal.account_id, contest_key=key)
                .on_conflict_do_nothing()
            )
            return True
