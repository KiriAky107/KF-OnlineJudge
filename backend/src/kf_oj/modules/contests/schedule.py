"""Publish contest windows and allow authenticated accounts to confirm participation."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from hmac import compare_digest
from uuid import UUID, uuid4

from pydantic import SecretStr
from sqlalchemy import case, delete, func, or_, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import undefer

from kf_oj.contracts.contests import (
    RATED_CAPACITY,
    ConfirmContestRegistration,
    ContestAccountBatch,
    ContestEditorPolicy,
    ContestPolicyDetail,
    ContestRegistrant,
    ContestRegistration,
    ContestRegistrationCaptcha,
    ContestRegistrations,
    ContestSchedule,
    ContestSchedulePage,
    ContestSettings,
    ContestStandings,
    ContestUnfreeze,
    DisabledContestAccounts,
    GenerateContestAccounts,
    PublishContest,
    UpdateContestEditorPolicy,
    validate_team_settings,
)
from kf_oj.contracts.contests import ContestEditorProblem as PublicEditorProblem
from kf_oj.contracts.judging_v2 import NodeAdmission
from kf_oj.contracts.problems import ProblemDetail
from kf_oj.core.secret_cipher import SecretCipher
from kf_oj.infra.cache_revisions import PublicProjection, standings_scope
from kf_oj.infra.redis import RedisServices
from kf_oj.modules.contests import captcha
from kf_oj.modules.contests.models import (
    ContestEditorProblem,
    ContestEntrant,
    ContestTeamRegistration,
    RatedContest,
    RegistrationCaptcha,
    ScheduledContest,
)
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
from kf_oj.modules.identity.public import (
    ContestAccountPort,
    Principal,
    contest_account_profiles,
)
from kf_oj.modules.problems.public import (
    ProblemUnavailable,
    editor_problem_titles,
    problem_detail,
    statement_image,
    submission_version_labels,
)
from kf_oj.modules.submissions.public import contest_submission_page, judge_group_available
from kf_oj.modules.teams.public import TeamPermissionDenied, TeamUnavailable, captained_roster

from .team_entries import contest_teams


class ScheduleUnavailable(LookupError):
    pass


class ScheduleConflict(ValueError):
    pass


class InvalidRegistrationCaptcha(ValueError):
    pass


class PrivateStandings(Exception):
    pass


def schedule_queries(
    now, *, page, limit, status=None, search=None, format=None, mode=None, rated=None
):
    contest = ScheduledContest
    filters = []
    if search:
        filters.append(
            or_(
                contest.key.icontains(search, autoescape=True),
                contest.title.icontains(search, autoescape=True),
            )
        )
    if format:
        filters.append(contest.format == format)
    if mode:
        filters.append(contest.participation_mode == mode)
    if rated is not None:
        filters.append(contest.is_rated == rated)

    upcoming = contest.starts_at > now
    running = (contest.starts_at <= now) & (contest.ends_at > now)
    phase, order = {
        "upcoming": (upcoming, [contest.starts_at]),
        "running": (running, [contest.ends_at]),
        "ended": (contest.ends_at <= now, [contest.ends_at.desc()]),
        "active": (
            contest.ends_at > now,
            [case((running, contest.ends_at), else_=contest.starts_at)],
        ),
        None: (true(), [contest.starts_at.desc()]),
    }[status]
    # Include transitions into the selected phase even when this page is empty.
    boundary = case((upcoming, contest.starts_at), (running, contest.ends_at))
    summary = (
        select(func.count().filter(phase), func.min(boundary)).select_from(contest).where(*filters)
    )
    rows = select(contest).where(*filters, phase).order_by(*order, contest.key)
    return summary, rows.offset((page - 1) * limit).limit(limit)


async def require_capacity(db, contest, additional: int, *, enabling=False):
    """Call under the schedule row lock, counting teams once regardless of roster size."""
    if not (contest.is_rated or enabling):
        return
    entries = ContestTeamRegistration if contest.participation_mode == "team" else ContestEntrant
    count = await db.scalar(
        select(func.count()).select_from(entries).where(entries.contest_key == contest.key)
    )
    if count + additional > RATED_CAPACITY:
        raise ScheduleConflict("contest_rated_capacity_exceeded")


class ContestSchedules:
    def __init__(
        self,
        sessions: async_sessionmaker,
        identity: ContestAccountPort,
        password_key: SecretStr | None,
        *,
        redis: RedisServices | None = None,
        admission: NodeAdmission | None = None,
    ) -> None:
        self.admission = admission
        self.redis = redis
        self.sessions = sessions
        self.identity = identity
        self.password_cipher = SecretCipher(password_key)

    async def list(self, status=None) -> tuple[ContestSchedule, ...]:
        return (await self.page(status=status, limit=100)).items

    async def page(self, *, page=1, limit=20, **filters) -> ContestSchedulePage:
        now = datetime.now(UTC)
        summary, rows = schedule_queries(now, page=page, limit=limit, **filters)
        async with self.sessions() as db:
            total, boundary = (await db.execute(summary)).one()
            result = await db.execute(
                rows.add_columns(RatedContest.settled_at).outerjoin(
                    RatedContest, RatedContest.key == ScheduledContest.key
                )
            )
            return ContestSchedulePage(
                items=tuple(
                    ContestSchedule.model_validate(row, from_attributes=True).model_copy(
                        update={"settled_at": settled}
                    )
                    for row, settled in result
                ),
                total=total,
                as_of=now,
                next_change_at=boundary,
            )

    async def detail(self, key: str) -> ContestSchedule:
        async with self.sessions() as db:
            row = await db.get(ScheduledContest, key)
            if row is None:
                raise ScheduleUnavailable
            settled = await db.scalar(
                select(RatedContest.settled_at).where(RatedContest.key == key)
            )
            return ContestSchedule.model_validate(row, from_attributes=True).model_copy(
                update={"settled_at": settled}
            )

    async def editor_policy(
        self, principal: Principal, key: str, policy: UpdateContestEditorPolicy | None = None
    ) -> ContestEditorPolicy:
        async with self.sessions.begin() as db:
            contest = await db.get(
                ScheduledContest,
                key,
                with_for_update=policy is not None,
                options=(undefer(ScheduledContest.password_ciphertext),),
            )
            await self.identity.require_administrator(db, principal)
            if contest is None:
                raise ScheduleUnavailable
            versions = await contest_versions(db, key)
            if policy is not None:
                group = (
                    policy.judge_node_group
                    if "judge_node_group" in policy.model_fields_set
                    else contest.judge_node_group
                )
                if group and (group != contest.judge_node_group or policy.version_ids != versions):
                    if not await judge_group_available(
                        db, group, policy.version_ids, self.admission
                    ):
                        raise ScheduleConflict("contest_judge_group_unavailable")
                started = contest.starts_at <= datetime.now(UTC)
                if policy.version_ids != versions:
                    if started:
                        raise ScheduleConflict("contest problems are fixed once the contest starts")
                    await self._set_problems(db, key, policy.version_ids)
                    versions = policy.version_ids
                optional = {
                    *ContestSettings.model_fields,
                    "discussion_disabled",
                    "judge_node_group",
                }
                updates = policy.model_dump(include=optional, exclude_unset=True)
                timing_settings = {
                    "format",
                    "oi_scoring_mode",
                    "freeze_minutes",
                    "participation_mode",
                    "max_team_size",
                }
                if started and any(
                    name in updates and updates[name] != getattr(contest, name)
                    for name in timing_settings
                ):
                    raise ScheduleConflict(
                        "contest scoring and freeze are fixed once the contest starts"
                    )
                mode = updates.get("registration_mode", contest.registration_mode)
                participation = updates.get("participation_mode", contest.participation_mode)
                try:
                    validate_team_settings(
                        participation, updates.get("format", contest.format), mode
                    )
                except ValueError as error:
                    raise ScheduleConflict(str(error)) from None
                if participation != contest.participation_mode:
                    entrants = select(ContestEntrant.account_id).where(
                        ContestEntrant.contest_key == key
                    )
                    if await db.scalar(select(entrants.exists())):
                        raise ScheduleConflict("contest_team_settings_have_registrants")
                if updates.get("is_rated") and not contest.is_rated:
                    await require_capacity(db, contest, 0, enabling=True)
                size = updates.get("max_team_size", contest.max_team_size)
                if participation == "team" and size < contest.max_team_size:
                    oversized = (
                        select(ContestEntrant.team_id)
                        .where(ContestEntrant.contest_key == key)
                        .group_by(ContestEntrant.team_id)
                        .having(func.count() > size)
                    )
                    if await db.scalar(select(oversized.exists())):
                        raise ScheduleConflict("contest_team_size_below_registered_roster")
                if mode == "contest_accounts_only" and mode != contest.registration_mode:
                    accounts = contest_account_profiles()
                    other_entrants = (
                        select(ContestEntrant.account_id)
                        .join(accounts, accounts.c.id == ContestEntrant.account_id)
                        .where(
                            ContestEntrant.contest_key == key,
                            accounts.c.contest_temp_key.is_distinct_from(key),
                        )
                    )
                    if await db.scalar(select(other_entrants.exists())):
                        raise ScheduleConflict("contest_has_regular_registrants")
                contest.password_ciphertext = self._password_ciphertext(
                    mode,
                    policy.password,
                    contest.password_ciphertext,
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
            labels = submission_version_labels(include_nonpublic=True)
            problems = (
                await db.execute(
                    select(labels.c.id, labels.c.title, labels.c.slug).where(
                        labels.c.id.in_(versions)
                    )
                )
            ).all()
            return ContestPolicyDetail(
                **values.model_dump(),
                password=self.password_cipher.decrypt(contest.password_ciphertext.encode())
                if contest.password_ciphertext is not None
                else None,
                titles={row.id: row.title for row in problems},
                slugs={row.id: row.slug for row in problems},
            )

    def _password_ciphertext(self, mode, password, existing=None) -> str | None:
        if mode != "password":
            return None
        if password is not None:
            return self.password_cipher.encrypt(password).decode()
        if existing is None:
            raise ScheduleConflict("contest_password_required")
        return existing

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
            progress = await problem_progress(db, contest, principal, now, versions)
            return tuple(
                PublicEditorProblem(
                    label=chr(65 + i),
                    version_id=v,
                    title=titles[v],
                    **progress[v],
                )
                for i, v in enumerate(versions)
                if v in titles
            )

    async def problem_detail(
        self,
        principal: Principal,
        key: str,
        version_id: UUID,
        client_ip: str | None,
        *,
        image_digest: str | None = None,
    ) -> ProblemDetail | bytes:
        async with self.sessions.begin() as db:
            await self.identity.require_active_session(db, principal)
            contest = await self._contest(db, key)
            now = datetime.now(UTC)
            if not await self._can_read_problems(db, contest, principal, client_ip, now):
                raise ContestAccessDenied("contest_problem_unavailable")
            if await db.get(ContestEditorProblem, (key, version_id)) is None:
                raise ProblemUnavailable("problem version unavailable")
            if image_digest is not None:
                return await statement_image(db, version_id, image_digest, contest=True)
            return await problem_detail(db, version_id, contest=True)

    async def publish(self, principal: Principal, body: PublishContest) -> ContestSchedule:
        async with self.sessions.begin() as db:
            await self.identity.require_administrator(db, principal)
            if body.key in {"agent-access", "my-rating"}:
                raise ScheduleConflict("contest key is reserved")
            if body.ends_at <= datetime.now(UTC):
                raise ScheduleConflict("contest has already ended")
            if body.judge_node_group and not await judge_group_available(
                db, body.judge_node_group, body.version_ids, self.admission
            ):
                raise ScheduleConflict("contest_judge_group_unavailable")
            values = body.model_dump(
                exclude={"version_ids", "contest_format", "password", "judge_node_group"}
            )
            ciphertext = self._password_ciphertext(body.registration_mode, body.password)
            values["title"] = body.title.strip()
            created = await db.scalar(
                insert(ScheduledContest)
                .values(
                    **values, password_ciphertext=ciphertext, judge_node_group=body.judge_node_group
                )
                .on_conflict_do_nothing()
                .returning(ScheduledContest.key)
            )
            if created is None:
                raise ScheduleConflict("contest key already exists")
            if body.version_ids:
                await self._set_problems(db, body.key, body.version_ids)
            return ContestSchedule.model_validate(values)

    @staticmethod
    async def _registration_status(db, principal: Principal, contest: ScheduledContest):
        entrant = await db.get(ContestEntrant, (principal.account_id, contest.key))
        if entrant is None:
            return ContestRegistration(confirmed=False, can_cancel=False)
        team = None
        can_cancel = principal.role == "user" and principal.contest_temp_key != contest.key
        if entrant.team_id is not None:
            record = await db.get(ContestTeamRegistration, (contest.key, entrant.team_id))
            team = (await contest_teams(db, contest.key, team_id=entrant.team_id))[entrant.team_id]
            can_cancel = record.registered_by_account_id == principal.account_id
        return ContestRegistration(
            confirmed=True,
            team=team,
            can_cancel=can_cancel and datetime.now(UTC) < contest.starts_at,
        )

    async def registration(self, principal: Principal, key: str) -> ContestRegistration:
        async with self.sessions.begin() as db:
            contest = await db.get(ScheduledContest, key, with_for_update={"read": True})
            if contest is None:
                raise ScheduleUnavailable
            await self.identity.require_active_session(db, principal)
            return await self._registration_status(db, principal, contest)

    async def _registration_contest(self, db, principal, key, client_ip, *, password=False):
        contest = await db.get(
            ScheduledContest,
            key,
            with_for_update=True if password else {"read": True},
            options=(undefer(ScheduledContest.password_ciphertext),) if password else None,
        )
        if contest is None:
            raise ScheduleUnavailable
        await self.identity.require_active_session(db, principal)
        now = datetime.now(UTC)
        require_contest_ip(contest, principal, client_ip, now)
        if contest.registration_mode == "contest_accounts_only":
            raise ContestAccessDenied("contest_accounts_only")
        if contest.ends_at <= now:
            raise ScheduleConflict("contest has already ended")
        return contest

    async def issue_registration_captcha(
        self, principal: Principal, key: str, client_ip: str | None
    ) -> ContestRegistrationCaptcha:
        if self.redis is not None:
            await self.redis.require_budget(
                "contest-captcha",
                str(principal.account_id),
                limit=10,
                seconds=60,
            )
        captcha_id = uuid4()
        code = captcha.generate_code()
        image = captcha.render_captcha(code)
        async with self.sessions.begin() as db:
            await self._registration_contest(db, principal, key, client_ip)
            await db.execute(
                delete(RegistrationCaptcha).where(RegistrationCaptcha.expires_at <= func.now())
            )
            values = {
                "captcha_id": captcha_id,
                "code_digest": captcha.code_digest(captcha_id, code),
                "expires_at": func.clock_timestamp() + timedelta(minutes=5),
            }
            await db.execute(
                insert(RegistrationCaptcha)
                .values(account_id=principal.account_id, contest_key=key, **values)
                .on_conflict_do_update(index_elements=["account_id", "contest_key"], set_=values)
            )
        return ContestRegistrationCaptcha(captcha_id=captcha_id, image_data_url=image)

    async def confirm_registration(
        self,
        principal: Principal,
        key: str,
        client_ip: str | None,
        body: ConfirmContestRegistration,
    ) -> ContestRegistration:
        async with self.sessions.begin() as db:
            contest = await self._registration_contest(db, principal, key, client_ip, password=True)
            challenge = (
                await db.execute(
                    delete(RegistrationCaptcha)
                    .where(
                        RegistrationCaptcha.account_id == principal.account_id,
                        RegistrationCaptcha.contest_key == key,
                        RegistrationCaptcha.captcha_id == body.captcha_id,
                    )
                    .returning(RegistrationCaptcha.code_digest, RegistrationCaptcha.expires_at)
                )
            ).one_or_none()
            code = body.captcha_code.get_secret_value()
            if (
                challenge is not None
                and challenge.expires_at > datetime.now(UTC)
                and code.isascii()
                and compare_digest(
                    challenge.code_digest,
                    captcha.code_digest(body.captcha_id, code),
                )
            ):
                if contest.participation_mode == "individual" and await is_entrant(
                    db, principal, key
                ):
                    return await self._registration_status(db, principal, contest)
                if contest.registration_mode == "password" and (
                    body.password is None
                    or not compare_digest(
                        body.password.get_secret_value().encode(),
                        self.password_cipher.decrypt(contest.password_ciphertext.encode()).encode(),
                    )
                ):
                    failure = ContestAccessDenied("contest_password_incorrect")
                else:
                    try:
                        if contest.participation_mode == "team":
                            await self._register_team(
                                db, principal, contest, body.team_id, client_ip
                            )
                        else:
                            if body.team_id is not None:
                                raise ScheduleConflict("contest_individual_registration_required")
                            await require_capacity(db, contest, 1)
                            await db.execute(
                                insert(ContestEntrant)
                                .values(account_id=principal.account_id, contest_key=key)
                                .on_conflict_do_nothing()
                            )
                    except (ContestAccessDenied, ScheduleConflict) as error:
                        failure = error
                    else:
                        return await self._registration_status(db, principal, contest)
            else:
                failure = InvalidRegistrationCaptcha()
        # Commit consumption even when the answer or contest password is incorrect.
        raise failure

    @staticmethod
    async def _register_team(db, principal, contest, team_id, client_ip):
        if team_id is None:
            raise ScheduleConflict("contest_team_selection_required")
        if principal.contest_temp_key is not None:
            raise ContestAccessDenied("contest_team_requires_regular_accounts")
        try:
            accounts = await captained_roster(db, principal, team_id)
        except (TeamPermissionDenied, TeamUnavailable):
            raise ContestAccessDenied("contest_team_captain_required") from None

        now = datetime.now(UTC)
        require_contest_ip(contest, principal, client_ip, now)
        if contest.ends_at <= now:
            raise ScheduleConflict("contest has already ended")
        if await db.get(ContestTeamRegistration, (contest.key, team_id)) is not None:
            return
        if len(accounts) > contest.max_team_size:
            raise ScheduleConflict("contest_team_size_exceeded")
        profiles = contest_account_profiles()
        temporary = select(profiles.c.id).where(
            profiles.c.id.in_(accounts), profiles.c.contest_temp_key.is_not(None)
        )
        if await db.scalar(select(temporary.exists())):
            raise ContestAccessDenied("contest_team_requires_regular_accounts")
        conflicts = select(ContestEntrant.account_id).where(
            ContestEntrant.contest_key == contest.key, ContestEntrant.account_id.in_(accounts)
        )
        if await db.scalar(select(conflicts.exists())):
            raise ScheduleConflict("contest_team_member_already_registered")

        await require_capacity(db, contest, 1)
        db.add(
            ContestTeamRegistration(
                contest_key=contest.key,
                team_id=team_id,
                registered_by_account_id=principal.account_id,
            )
        )
        await db.flush()
        await db.execute(
            insert(ContestEntrant),
            [
                {"contest_key": contest.key, "team_id": team_id, "account_id": aid}
                for aid in accounts
            ],
        )

    async def cancel_registration(self, principal: Principal, key: str) -> ContestRegistration:
        async with self.sessions.begin() as db:
            contest = await db.get(
                ScheduledContest,
                key,
                with_for_update=True,
            )
            if contest is None:
                raise ScheduleUnavailable
            await self.identity.require_active_session(db, principal)
            if contest.participation_mode == "team":
                if contest.starts_at <= datetime.now(UTC):
                    raise ScheduleConflict("contest_registration_cancellation_closed")
                team = await db.scalar(
                    select(ContestTeamRegistration).where(
                        ContestTeamRegistration.contest_key == key,
                        ContestTeamRegistration.registered_by_account_id == principal.account_id,
                    )
                )
                if team is not None:
                    await db.delete(team)
                elif await is_entrant(db, principal, key):
                    raise ContestAccessDenied("contest_team_captain_required")
                return ContestRegistration(confirmed=False, can_cancel=False)
            if principal.contest_temp_key == key:
                raise ContestAccessDenied("contest_temp_account_cannot_cancel")
            if principal.role != "user":
                raise ContestAccessDenied("contest_cancel_requires_regular_account")
            await db.execute(
                delete(ContestEntrant).where(
                    ContestEntrant.account_id == principal.account_id,
                    ContestEntrant.contest_key == key,
                )
            )
            if contest.starts_at <= datetime.now(UTC):
                raise ScheduleConflict("contest_registration_cancellation_closed")
            return ContestRegistration(confirmed=False, can_cancel=False)

    async def registrations(self, key: str, offset: int, limit: int) -> ContestRegistrations:
        async with self.sessions() as db:
            await self._contest(db, key)
            entrants = (
                select(ContestEntrant.account_id, ContestEntrant.registered_at)
                .where(ContestEntrant.contest_key == key)
                .cte()
            )
            accounts = contest_account_profiles()
            page = (
                select(
                    accounts.c.username,
                    accounts.c.nickname,
                    accounts.c.avatar_id,
                    accounts.c.contest_temp_key.is_not(None).label("temporary"),
                    entrants.c.registered_at,
                )
                .join_from(entrants, accounts, accounts.c.id == entrants.c.account_id)
                .order_by(entrants.c.registered_at.desc().nulls_last(), accounts.c.username)
                .offset(offset)
                .limit(limit)
                .subquery()
            )
            total = select(func.count().label("total")).select_from(entrants).subquery()
            rows = (
                (
                    await db.execute(
                        select(total.c.total, page)
                        .outerjoin_from(total, page, true())
                        .order_by(page.c.registered_at.desc().nulls_last(), page.c.username)
                    )
                )
                .mappings()
                .all()
            )
            return ContestRegistrations(
                total=rows[0]["total"],
                items=tuple(
                    ContestRegistrant.model_validate({name: row[name] for name in page.c.keys()})
                    for row in rows
                    if row["username"] is not None
                ),
            )

    async def generate_temp_accounts(
        self,
        principal: Principal,
        key: str,
        body: GenerateContestAccounts,
    ) -> ContestAccountBatch:
        async with self.sessions.begin() as db:
            contest = await self._contest(db, key, lock=True)
            if contest.participation_mode == "team":
                raise ScheduleConflict("contest_team_requires_regular_accounts")
            expires_at = body.expires_at or contest.ends_at + timedelta(hours=24)
            if expires_at <= datetime.now(UTC):
                raise ScheduleConflict("contest_account_expiry_must_be_future")
            await require_capacity(db, contest, body.count)
            accounts = await self.identity.create_contest_accounts(
                db, principal, key, expires_at, body
            )
            await db.execute(
                insert(ContestEntrant),
                [{"contest_key": key, "account_id": account_id} for account_id, _ in accounts],
            )
            return ContestAccountBatch(
                expires_at=expires_at,
                accounts=tuple(credential for _, credential in accounts),
            )

    async def disable_temp_accounts(
        self, principal: Principal, key: str
    ) -> DisabledContestAccounts:
        async with self.sessions.begin() as db:
            await self._contest(db, key, lock=True)
            disabled = await self.identity.disable_contest_accounts(db, principal, key)
            return DisabledContestAccounts(disabled=disabled)

    async def standings(
        self,
        key: str,
        visitor: Callable[[], Awaitable[Principal | None]],
        client_ip: str | None,
        *,
        live: bool,
    ) -> ContestStandings:
        async def board(db, contest, now, cutoff):
            return (
                await Board.load(
                    db,
                    contest,
                    now,
                    cutoff=cutoff if cutoff is not None and cutoff <= now else None,
                    oi_hidden=not live and contest.format == "oi" and now < contest.ends_at,
                )
            ).snapshot()

        async def load_public(db):
            contest = await self._contest(db, key)
            if not contest.public_standings:
                raise PrivateStandings
            now = datetime.now(UTC)
            cutoff = freeze_at(contest)
            boundary = min(
                (
                    time
                    for time in (contest.starts_at, cutoff, contest.ends_at)
                    if time is not None and time > now
                ),
                default=None,
            )
            return PublicProjection(await board(db, contest, now, cutoff), boundary)

        if self.redis is not None and not live:
            try:
                return await self.redis.public_value(
                    self.sessions, standings_scope(key), ContestStandings, load_public, ttl=30
                )
            except PrivateStandings:
                pass

        principal = await visitor()
        async with self.sessions() as db:
            contest = await self._contest(db, key)
            now = datetime.now(UTC)
            await require_standings_access(db, contest, principal, client_ip, now)
            if live and (principal is None or not principal.is_administrator):
                raise ContestAccessDenied("contest_live_view_admin_required")
            return await board(db, contest, now, None if live else freeze_at(contest))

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
