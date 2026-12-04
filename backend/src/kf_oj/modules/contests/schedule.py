"""Publish contest windows and allow authenticated accounts to confirm participation."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from kf_oj.contracts.contests import (
    ContestEditorPolicy,
    ContestPolicyDetail,
    ContestSchedule,
    ContestSettings,
    ContestUnfreeze,
    PublishContest,
)
from kf_oj.contracts.contests import ContestEditorProblem as PublicEditorProblem
from kf_oj.contracts.problems import ProblemDetail
from kf_oj.modules.contests.models import ContestEditorProblem, ContestEntrant, ScheduledContest
from kf_oj.modules.contests.public import (
    ContestAccessDenied,
    freeze_at,
    hidden_contest_result,
    is_entrant,
    require_contest_ip,
)
from kf_oj.modules.contests.standings import (
    Board,
    contest_versions,
    problem_progress,
    require_standings_access,
)
from kf_oj.modules.identity.public import AdministrationPort, Principal
from kf_oj.modules.problems.public import ProblemUnavailable, editor_problem_titles, problem_detail
from kf_oj.modules.submissions.public import contest_submission_page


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
            versions = await contest_versions(db, key)
            if policy is not None:
                started = contest.starts_at <= datetime.now(UTC)
                if policy.version_ids != versions:
                    if started:
                        raise ScheduleConflict("contest problems are fixed once the contest starts")
                    await self._set_problems(db, key, policy.version_ids)
                    versions = policy.version_ids
                optional = {*ContestSettings.model_fields, "agent_disabled", "discussion_disabled"}
                updates = policy.model_dump(include=optional, exclude_unset=True)
                timing_settings = {"format", "oi_scoring_mode", "freeze_minutes"}
                if started and any(
                    name in updates and updates[name] != getattr(contest, name)
                    for name in timing_settings
                ):
                    raise ScheduleConflict(
                        "contest scoring and freeze are fixed once the contest starts"
                    )
                for name, value in updates.items():
                    setattr(contest, name, value)
                contest.semantic_completion_enabled = policy.semantic_completion_enabled

            values = ContestEditorPolicy.model_validate(
                {
                    name: getattr(contest, name)
                    for name in ContestEditorPolicy.model_fields
                    if name != "version_ids"
                }
                | {"version_ids": versions}
            )
            if policy is not None:
                return values
            return ContestPolicyDetail(
                **values.model_dump(),
                titles=await editor_problem_titles(db, versions, contest=True),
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

    @staticmethod
    async def _can_read_problems(db, contest, principal, client_ip, now) -> bool:
        if now < contest.starts_at:
            return False
        if now >= contest.ends_at:
            return contest.allow_upsolving
        require_contest_ip(contest, principal, client_ip, now)
        return principal.is_administrator or await is_entrant(db, principal, contest.key)

    async def editor_problems(
        self, principal: Principal, key: str, client_ip: str | None = None
    ) -> tuple[PublicEditorProblem, ...]:
        async with self.sessions.begin() as db:
            await self.identity.require_active_session(db, principal)
            contest = await db.get(ScheduledContest, key)
            now = datetime.now(UTC)
            if contest is None or not await self._can_read_problems(
                db, contest, principal, client_ip, now
            ):
                return ()
            versions = await contest_versions(db, key)
            titles = await editor_problem_titles(db, versions, contest=True)
            progress = await problem_progress(db, contest, principal, now)
            return tuple(
                PublicEditorProblem(
                    label=chr(65 + i),
                    version_id=v,
                    title=titles[v],
                    status=progress.get(v, "unsolved"),
                )
                for i, v in enumerate(versions)
                if v in titles
            )

    async def problem_detail(
        self, principal: Principal, key: str, version_id: UUID, client_ip: str | None
    ) -> ProblemDetail:
        async with self.sessions.begin() as db:
            await self.identity.require_active_session(db, principal)
            contest = await self._contest(db, key)
            now = datetime.now(UTC)
            if not await self._can_read_problems(db, contest, principal, client_ip, now):
                raise ContestAccessDenied("contest_problem_unavailable")
            if await db.get(ContestEditorProblem, (key, version_id)) is None:
                raise ProblemUnavailable("problem version unavailable")
            return await problem_detail(db, version_id, contest=True)

    async def publish(self, principal: Principal, body: PublishContest) -> ContestSchedule:
        async with self.sessions.begin() as db:
            await self.identity.require_administrator(db, principal)
            if body.key in {"agent-access", "my-rating"}:
                raise ScheduleConflict("contest key is reserved")
            if body.ends_at <= datetime.now(UTC):
                raise ScheduleConflict("contest has already ended")
            values = body.model_dump(exclude={"version_ids", "contest_format"})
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

    async def registration(
        self, principal: Principal, key: str, *, confirm=False, client_ip: str | None = None
    ) -> bool:
        async with self.sessions.begin() as db:
            await self.identity.require_active_session(db, principal)
            contest = await db.get(ScheduledContest, key)
            if contest is None:
                raise ScheduleUnavailable
            now = datetime.now(UTC)
            if confirm:
                require_contest_ip(contest, principal, client_ip, now)
            if await is_entrant(db, principal, key):
                return True
            if not confirm:
                return False
            if contest.ends_at <= now:
                raise ScheduleConflict("contest has already ended")
            await db.execute(
                insert(ContestEntrant)
                .values(account_id=principal.account_id, contest_key=key)
                .on_conflict_do_nothing()
            )
            return True

    async def standings(self, key, principal, client_ip, *, live):
        async with self.sessions() as db:
            contest = await self._contest(db, key)
            now = datetime.now(UTC)
            await require_standings_access(db, contest, principal, client_ip, now)
            administrator = principal is not None and principal.is_administrator
            if live and not administrator:
                raise ContestAccessDenied("contest_live_view_admin_required")
            cutoff = freeze_at(contest)
            board = await Board.load(
                db,
                contest,
                now,
                cutoff=cutoff if not live and cutoff is not None and cutoff <= now else None,
                oi_hidden=contest.format == "oi" and now < contest.ends_at and not live,
            )
            return board.snapshot()

    async def resolver(self, key, principal, client_ip):
        async with self.sessions() as db:
            contest = await self._contest(db, key)
            now = datetime.now(UTC)
            await require_standings_access(db, contest, principal, client_ip, now)
            cutoff = freeze_at(contest)
            if now < contest.ends_at or cutoff is None:
                raise ScheduleConflict("resolver requires an ended, frozen contest")
            board = await Board.load(db, contest, now, cutoff=cutoff)
            return board.resolve()

    async def unfreeze(self, principal, key) -> ContestUnfreeze:
        async with self.sessions.begin() as db:
            await self.identity.require_administrator(db, principal)
            contest = await self._contest(db, key, lock=True)
            if contest.unfrozen_at is None:
                now = datetime.now(UTC)
                cutoff = freeze_at(contest)
                if cutoff is None or now < cutoff:
                    raise ScheduleConflict("contest standings are not frozen")
                contest.unfrozen_at = now
            return ContestUnfreeze(unfrozen_at=contest.unfrozen_at)

    async def submissions(self, principal, key, client_ip, after, limit):
        async with self.sessions() as db:
            contest = await self._contest(db, key)
            now = datetime.now(UTC)
            require_contest_ip(contest, principal, client_ip, now)

            def hidden(created_at, upsolving):
                return not principal.is_administrator and hidden_contest_result(
                    contest,
                    created_at,
                    upsolving,
                    now,
                )

            return await contest_submission_page(
                db,
                key,
                principal,
                after,
                limit,
                scoring=contest.format == "oi",
                hidden=hidden,
            )

    @staticmethod
    async def _contest(db, key, *, lock=False):
        contest = await db.get(ScheduledContest, key, with_for_update=lock)
        if contest is None:
            raise ScheduleUnavailable
        return contest
