"""Bounded evidence, deterministic recommendations, and owner-scoped plans."""

import hashlib
from collections import Counter
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4, uuid5

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert

from kf_oj.contracts.agent_learning import (
    FocusedTrainingParameters,
    FocusedTrainingResult,
    PeriodicReviewParameters,
    PeriodicReviewResult,
)
from kf_oj.contracts.learning import (
    CreateTraining,
    CreateTrainingFollowUp,
    Difficulty,
    EditOfficialTraining,
    EditTrainingPublication,
    FocusedTrainingSchedule,
    LearningEvidence,
    LearningOverview,
    LearningParameters,
    LearningRecommendations,
    ManagedTrainingDetail,
    ManagedTrainingItem,
    ManagedTrainingPage,
    ManagedTrainingSummary,
    PeriodicReviewSchedule,
    PersonalNotePage,
    PrerequisiteGap,
    ProblemNoteView,
    RecommendedProblem,
    StoredTrainingParameters,
    TagStatistic,
    TeamTrainingReview,
    TrainingDetail,
    TrainingFeedback,
    TrainingItem,
    TrainingPage,
    TrainingPublicationDetail,
    TrainingPublicationItem,
    TrainingPublicationPage,
    TrainingPublicationSummary,
    TrainingRankingProfile,
    TrainingResume,
    TrainingSummary,
    TrainingTiming,
    TrainingVisibility,
    feedback_priority,
    focused_exercise_count,
    practice_priority,
    practice_reason,
)
from kf_oj.contracts.learning_model import LearningHintCeiling
from kf_oj.modules.identity.public import (
    ActiveSessionPort,
    AdministrationPort,
    Principal,
    enabled_account_ids,
)
from kf_oj.modules.problems import public as problems
from kf_oj.modules.submissions import public as records
from kf_oj.modules.teams.public import require_team_role

from .agent_models import AgentPlanLinkRow
from .community_trainings import plan_versions, public_training_detail, public_training_page
from .coverage import choose_for_coverage, goal_coverage, matches_goals
from .feedback import matching_feedback, recent_feedback
from .feedback import reason as feedback_reason
from .models import (
    LearningPlan,
    LearningPlanItem,
    ProblemNote,
    TrainingFeedbackRow,
    TrainingPublication,
    TrainingPublicationItemRow,
)
from .notes import personal_notes
from .practice import first_hint_dates, recent_plan_dates, training_timing
from .prerequisites import accepted_prerequisite_evidence
from .public import (
    IdempotencyConflict,
    LearningUnavailable,
    NoCandidates,
    TrainingSourceUnavailable,
)
from .training_review import team_training_review

RULE_VERSION = "learning-rules-v1"
AGENT_PLAN_RULE_VERSION = "agent-rules-v1"
FEEDBACK_RULE_VERSION = "learning-rules-v2"
AGENT_FEEDBACK_RULE_VERSION = "agent-rules-v2"
TIMING_RULE_VERSION = "learning-rules-v3"
AGENT_TIMING_RULE_VERSION = "agent-rules-v3"
PREREQUISITE_RULE_VERSION = "learning-rules-v4"
AGENT_PREREQUISITE_RULE_VERSION = "agent-rules-v4"
COVERAGE_RULE_VERSION = "learning-rules-v5"
AGENT_COVERAGE_RULE_VERSION = "agent-rules-v5"
WEIGHTED_RULE_VERSION = "learning-rules-v6"
AGENT_WEIGHTED_RULE_VERSION = "agent-rules-v6"
ASSISTED_REVIEW_RULE_VERSION = "learning-rules-v7"
AGENT_ASSISTED_REVIEW_RULE_VERSION = "agent-rules-v7"
# Weights correspond to timing, difficulty self-assessment and unresolved submissions.
RANKING_WEIGHTS: dict[TrainingRankingProfile, tuple[int, int, int]] = {
    "feedback_first": (2, 5, 1),
    "unresolved_first": (2, 1, 5),
}
ORDINARY = frozenset(
    (
        "accepted",
        "wrong_answer",
        "presentation_error",
        "compilation_error",
        "runtime_error",
        "time_limit_exceeded",
        "memory_limit_exceeded",
        "output_limit_exceeded",
    )
)


def evidence(record):
    return LearningEvidence(
        submission_id=record.submission_id,
        evaluation_id=record.evaluation_id,
        problem_id=record.problem_id,
        problem_version_id=record.version_id,
        submitted_at=record.created_at,
        verdict=record.verdict,
        state=record.state,
    )


async def visible_training_snapshots(session, principal, plan, rows, now):
    snapshots = [RecommendedProblem.model_validate(row.snapshot) for row in rows]
    hidden = await records.hidden_training_snapshot_submissions(
        session,
        principal,
        {item.problem_version_id for item in snapshots},
        {record.submission_id for item in snapshots for record in item.evidence}
        | {proof.evidence.submission_id for item in snapshots for proof in item.prerequisites},
        created_at=plan.created_at,
        as_of=now,
    )
    if not hidden:
        return snapshots
    hidden_versions = set(hidden.values())
    for index, item in enumerate(snapshots):
        evidence = tuple(record for record in item.evidence if record.submission_id not in hidden)
        prerequisites = tuple(
            proof for proof in item.prerequisites if proof.evidence.submission_id not in hidden
        )
        masked_version = item.problem_version_id in hidden_versions
        if masked_version or evidence != item.evidence or prerequisites != item.prerequisites:
            # Older snapshots may contain verdict-derived reasons and timing as well as receipts.
            snapshots[index] = item.model_copy(
                update={
                    "evidence": evidence,
                    "prerequisites": prerequisites,
                    "reasons": (),
                    "previously_accepted": item.previously_accepted and not masked_version,
                    "timing": None if masked_version else item.timing,
                }
            )
    return snapshots


async def _lock_training_request(session, owner_id: UUID, request_id: UUID) -> None:
    key = int.from_bytes(
        hashlib.sha256(f"{owner_id}:{request_id}".encode()).digest()[:8],
        "big",
        signed=True,
    )
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def ordinary(record):
    return record.state == "finished" and record.verdict in ORDINARY and record.failure_code is None


def summarize(history, versions, now):
    # Submission is the student attempt unit, never infrastructure attempt rows.
    unique = {r.submission_id: r for r in history.records}
    rows = sorted(unique.values(), key=lambda r: (r.created_at, str(r.submission_id)), reverse=True)
    samples = [r for r in rows if ordinary(r)]
    accepted = [r for r in samples if r.verdict == "accepted"]
    tags = sorted(
        {t for r in samples if r.version_id in versions for t in versions[r.version_id].tags}
    )
    return LearningOverview(
        generated_at=now,
        rule_version=RULE_VERSION,
        since=now - timedelta(days=90),
        limit=500,
        truncated=history.truncated,
        earliest_record_at=min((r.created_at for r in rows), default=None),
        submission_count=len(rows),
        ordinary_sample_count=len(samples),
        distinct_problem_count=len({r.problem_id for r in rows}),
        accepted_problem_count=len({r.problem_id for r in accepted}),
        accepted_version_ids=tuple(sorted({r.version_id for r in accepted}, key=str)),
        verdict_counts=dict(Counter(r.verdict for r in samples)),
        tags=tuple(
            TagStatistic(
                tag=t,
                sample_count=len(rs),
                accepted_count=sum(r.verdict == "accepted" for r in rs),
                non_accepted_count=sum(r.verdict != "accepted" for r in rs),
                evidence=tuple(evidence(r) for r in rs),
            )
            for t in tags
            for rs in [
                [
                    r
                    for r in samples
                    if r.version_id in versions and t in versions[r.version_id].tags
                ]
            ]
        ),
        recent=tuple(evidence(r) for r in rows),
        missing_metadata_count=sum(
            r.version_id not in versions or not versions[r.version_id].metadata_revision
            for r in rows
        ),
        metadata_revisions={
            r.version_id: versions[r.version_id].metadata_revision
            if r.version_id in versions
            else None
            for r in rows
        },
    )


def rank_candidates(
    candidates,
    parameters,
    history,
    versions,
    accepted,
    now,
    feedback=(),
    *,
    timings=None,
    prerequisite_evidence=None,
    similar_tags: tuple[str, ...] = (),
):
    practice = timings or {}
    prerequisites = prerequisite_evidence or {}
    goals = set(parameters.tags)
    cover_each_goal = parameters.cover_each_goal and bool(goals)
    unresolved = [
        r
        for r in history.records
        if r.created_at <= now
        and ordinary(r)
        and r.verdict != "accepted"
        and r.version_id not in accepted
    ]

    def matching(c):
        return [
            r
            for r in unresolved
            if r.version_id in versions and set(c.tags) & set(versions[r.version_id].tags)
        ]

    eligible = [
        c
        for c in candidates
        if c.available
        and c.is_current_version
        and matches_goals(c.tags, goals, cover_each_goal)
        and (parameters.difficulty is None or parameters.difficulty == c.difficulty)
    ]
    requires_practice = any(candidate.prerequisite_tags for candidate in eligible)
    missing_by_candidate = [
        set(candidate.prerequisite_tags).difference(prerequisites) for candidate in eligible
    ]
    missing_tags = sorted(set().union(*missing_by_candidate))
    gap = (
        PrerequisiteGap(
            affected_candidates=sum(bool(missing) for missing in missing_by_candidate),
            missing_tags=tuple(missing_tags[:20]),
            remaining_tags=max(0, len(missing_tags) - 20),
        )
        if missing_tags
        else None
    )
    eligible = [
        candidate
        for candidate, missing in zip(eligible, missing_by_candidate, strict=True)
        if not missing
    ]
    sources = {c.version_id: matching_feedback(c.tags, feedback) for c in eligible}
    related_records = {c.version_id: matching(c) for c in eligible}
    weights = RANKING_WEIGHTS.get(parameters.ranking_profile)

    def order(candidate):
        signals = (
            practice_priority(candidate.version_id in accepted, practice.get(candidate.version_id)),
            feedback_priority(candidate.difficulty, sources[candidate.version_id]),
            int(not related_records[candidate.version_id]),
        )
        weighted = (
            sum(weight * signal for weight, signal in zip(weights, signals, strict=True))
            if weights is not None
            else 0
        )
        return (
            -len(similar_goals.intersection(candidate.tags)),
            weighted,
            *signals,
            {"easy": 0, "medium": 1, "hard": 2}.get(candidate.difficulty, 3),
            str(candidate.problem_id),
            str(candidate.version_id),
        )

    similar_goals = set(similar_tags)
    eligible.sort(key=order)
    unique = {}
    for c in eligible:
        unique.setdefault(c.problem_id, c)
    ordered = list(unique.values())
    selected = (
        choose_for_coverage(ordered, goals, parameters.count)
        if cover_each_goal
        else ordered[: parameters.count]
    )
    items = []
    for c in selected:
        reasons = [
            "本版本已有历史 AC，可用于复习"
            if c.version_id in accepted
            else "本人全历史中本版本未见 AC"
        ]
        timing = practice.get(c.version_id)
        own_prerequisites = tuple(prerequisites[tag] for tag in c.prerequisite_tags)
        if own_prerequisites:
            reasons.append("本人已有符合条件的先修通过记录")
        if timing is not None:
            reasons.append(practice_reason(timing))
        if cover_each_goal:
            matched = "、".join(tag for tag in dict.fromkeys(parameters.tags) if tag in c.tags)
            reasons.append(f"覆盖目标知识点 {matched}")
        elif parameters.tags:
            reasons.append("匹配所选知识点")
        related = related_records[c.version_id]
        if related:
            reasons.append("近期同标签有未解决的普通判定，仅作为练习方向，不代表知识点掌握程度")
        if not c.metadata_revision:
            reasons.append("尚无学习元数据，不推测难度或知识点")
        source = sources[c.version_id]
        if source:
            reasons.append(feedback_reason(source))
        items.append(
            RecommendedProblem(
                problem_id=c.problem_id,
                problem_version_id=c.version_id,
                slug=c.slug,
                title=c.title,
                tags=c.tags,
                difficulty=c.difficulty,
                metadata_revision=c.metadata_revision or None,
                previously_accepted=c.version_id in accepted,
                reasons=tuple(reasons),
                evidence=tuple(evidence(r) for r in related),
                feedback_evidence=source,
                timing=timing,
                prerequisites=own_prerequisites,
            )
        )
    gaps = [gap.message()] if gap is not None else []
    if len(items) < parameters.count:
        gaps.append("当前可用且符合条件的真实题目不足")
    if any(not c.metadata_revision for c in candidates):
        gaps.append("部分题目缺少学习元数据，不能用于未知标签或难度的匹配")
    rule_version = RULE_VERSION
    if any(timing.first_acceptance_kind == "assisted" for timing in practice.values()):
        rule_version = ASSISTED_REVIEW_RULE_VERSION
    elif weights is not None:
        rule_version = WEIGHTED_RULE_VERSION
    elif cover_each_goal:
        rule_version = COVERAGE_RULE_VERSION
    elif requires_practice:
        rule_version = PREREQUISITE_RULE_VERSION
    elif practice:
        rule_version = TIMING_RULE_VERSION
    elif any(sources.values()):
        rule_version = FEEDBACK_RULE_VERSION
    return LearningRecommendations(
        generated_at=now,
        rule_version=rule_version,
        parameters=parameters,
        items=tuple(items),
        gaps=tuple(gaps),
        prerequisite_gap=gap,
        goal_coverage=goal_coverage(parameters.tags, (c.tags for c in selected))
        if cover_each_goal
        else None,
    )


class LearningService:
    def __init__(self, sessions):
        self.sessions = sessions

    async def overview(self, principal):
        now = datetime.now(UTC)
        async with self.sessions() as session:
            history = await records.learning_records(
                session, principal, since=now - timedelta(days=90), as_of=now, limit=500
            )
            versions = await problems.learning_versions(
                session, {r.version_id for r in history.records}
            )
            return summarize(history, versions, now)

    async def _recommend(
        self,
        session,
        principal,
        parameters,
        *,
        allowed_difficulties: tuple[Difficulty, ...] = (),
        exclude_problem_ids: tuple[UUID, ...] = (),
        similar_tags: tuple[str, ...] = (),
        as_of: datetime | None = None,
    ):
        now = as_of or datetime.now(UTC)
        candidates = await problems.learning_candidates(
            session,
            tags=similar_tags or parameters.tags,
            difficulty=parameters.difficulty,
            allowed_difficulties=allowed_difficulties,
            match_any_tag=bool(similar_tags) or parameters.cover_each_goal,
            limit=500,
        )
        truncated = len(candidates) > 500
        excluded = set(exclude_problem_ids)
        candidates = [
            candidate for candidate in candidates[:500] if candidate.problem_id not in excluded
        ]
        history = await records.learning_records(
            session, principal, since=now - timedelta(days=90), as_of=now, limit=500
        )
        ids = {r.version_id for r in history.records} | {c.version_id for c in candidates}
        versions = await problems.learning_versions(session, ids)
        practice = await records.learning_practice(session, principal, ids, as_of=now)
        accepted = {version for version, dates in practice.items() if dates.last_accepted_at}
        last_planned = await recent_plan_dates(
            session, principal.account_id, {candidate.problem_id for candidate in candidates}, now
        )
        first_hints = await first_hint_dates(
            session,
            principal.account_id,
            accepted.intersection(candidate.version_id for candidate in candidates),
            now,
        )
        timings: dict[UUID, TrainingTiming] = {}
        for candidate in candidates:
            timing = training_timing(
                practice.get(candidate.version_id),
                last_planned.get(candidate.problem_id),
                now,
                first_hint_at=first_hints.get(candidate.version_id),
            )
            if timing is not None:
                timings[candidate.version_id] = timing
        feedback = await recent_feedback(session, principal.account_id, now)
        prerequisites = await accepted_prerequisite_evidence(
            session, principal.account_id, candidates, now
        )
        result = rank_candidates(
            candidates,
            parameters,
            history,
            versions,
            accepted,
            now,
            feedback,
            timings=timings,
            prerequisite_evidence=prerequisites,
            similar_tags=similar_tags,
        )
        return result.model_copy(
            update={
                "candidate_limit": 500,
                "candidates_truncated": truncated,
                "gaps": result.gaps
                + (("候选范围超过500题，本次仅在稳定ID排序的前500题中推荐",) if truncated else ()),
            }
        )

    async def recommend(
        self,
        principal,
        parameters,
        *,
        allowed_difficulties: tuple[Difficulty, ...] = (),
        exclude_problem_ids: tuple[UUID, ...] = (),
        as_of: datetime | None = None,
    ):
        async with self.sessions() as session:
            return await self._recommend(
                session,
                principal,
                parameters,
                allowed_difficulties=allowed_difficulties,
                exclude_problem_ids=exclude_problem_ids,
                as_of=as_of,
            )

    async def recommend_similar(
        self, session, principal, source, count: int, skill: FocusedTrainingParameters
    ):
        levels: tuple[Difficulty, ...] = ("easy", "medium", "hard")
        return await self._recommend(
            session,
            principal,
            LearningParameters(
                count=count,
                ranking_profile=skill.ranking_profile,
            ),
            allowed_difficulties=levels[
                levels.index(skill.minimum_difficulty) : levels.index(skill.maximum_difficulty) + 1
            ],
            exclude_problem_ids=(source.problem_id,),
            similar_tags=source.tags,
        )

    async def create(
        self,
        principal,
        body: CreateTraining | CreateTrainingFollowUp,
        *,
        source_plan_id: UUID | None = None,
    ):
        payload = body.model_dump_json()
        if source_plan_id is not None:
            payload = f"training-follow-up-v1:{source_plan_id}:{payload}"
        digest = hashlib.sha256(payload.encode()).hexdigest()
        async with self.sessions.begin() as session:
            # Serialize only this owner's idempotency key, including concurrent double clicks.
            await _lock_training_request(session, principal.account_id, body.idempotency_key)
            source = None
            if source_plan_id is not None:
                source = await self._owned_plan(session, principal, source_plan_id)
                if source is None:
                    raise TrainingSourceUnavailable("source training unavailable")
            plan = await session.scalar(
                select(LearningPlan).where(
                    LearningPlan.owner_id == principal.account_id,
                    LearningPlan.idempotency_key == body.idempotency_key,
                )
            )
            if plan:
                if plan.request_digest != digest:
                    raise IdempotencyConflict("idempotency key reused with different request")
                return await self._detail(session, principal, plan.id)

            if source is None:
                assert isinstance(body, CreateTraining)
                title = body.title
                parameters = StoredTrainingParameters.model_validate(
                    body.model_dump(include=set(LearningParameters.model_fields))
                )
            else:
                assert isinstance(body, CreateTrainingFollowUp)
                title = source.title
                parameters = StoredTrainingParameters.model_validate(source.parameters).model_copy(
                    update={"previous_plan_id": source.id}
                )
                changes = body.model_dump(exclude={"idempotency_key"}, exclude_none=True)
                if changes:
                    saved_schedule = parameters.schedule
                    if (
                        saved_schedule is None
                        or not changes.keys() <= type(saved_schedule).model_fields.keys()
                    ):
                        raise LearningUnavailable("time settings do not match the source training")
                    count = parameters.count
                    if (
                        isinstance(saved_schedule, FocusedTrainingSchedule)
                        and body.daily_minutes is not None
                        and body.daily_minutes != saved_schedule.daily_minutes
                    ):
                        count = focused_exercise_count(body.daily_minutes)
                    if (
                        isinstance(saved_schedule, PeriodicReviewSchedule)
                        and body.sessions_per_week is not None
                        and body.sessions_per_week != saved_schedule.sessions_per_week
                    ):
                        count = body.sessions_per_week
                    parameters = parameters.model_copy(
                        update={
                            "schedule": saved_schedule.model_copy(update=changes),
                            "count": count,
                        }
                    )
            result = await self._recommend(
                session,
                principal,
                parameters.selection(),
                allowed_difficulties=parameters.allowed_difficulties,
            )
            if not result.items:
                raise NoCandidates("no available matching problems")
            current = await problems.learning_selected(
                session, {i.problem_version_id for i in result.items}
            )
            if any(
                i.problem_version_id not in current
                or not current[i.problem_version_id].available
                or not current[i.problem_version_id].is_current_version
                or (current[i.problem_version_id].metadata_revision or None) != i.metadata_revision
                for i in result.items
            ):
                raise LearningUnavailable("recommendation changed; regenerate")
            verified = await self._verify_prerequisites(session, principal, current, result.items)
            schedule = parameters.schedule
            estimated = (
                schedule.daily_minutes // len(result.items)
                if isinstance(schedule, FocusedTrainingSchedule)
                else None
            )
            plan = LearningPlan(
                id=uuid4(),
                owner_id=principal.account_id,
                idempotency_key=body.idempotency_key,
                request_digest=digest,
                title=title,
                rule_version=result.rule_version,
                parameters=parameters.model_dump(mode="json"),
                max_hint_level=source.max_hint_level if source else "L3",
            )
            await self._persist_training(
                session,
                plan,
                tuple(
                    item.model_copy(
                        update={
                            "prerequisites": verified[item.problem_version_id],
                            "estimated_minutes": estimated,
                        }
                    )
                    for item in result.items
                ),
            )
            return await self._detail(session, principal, plan.id)

    @staticmethod
    async def _verify_prerequisites(session, principal, current, items):
        evidence_by_tag = await accepted_prerequisite_evidence(
            session, principal.account_id, current.values(), datetime.now(UTC)
        )
        verified = {}
        for item in items:
            current_tags = current[item.problem_version_id].prerequisite_tags
            earlier_tags = {proof.tag for proof in item.prerequisites}
            if earlier_tags != set(current_tags) or any(
                tag not in evidence_by_tag for tag in current_tags
            ):
                raise LearningUnavailable("training prerequisites changed; regenerate")
            verified[item.problem_version_id] = tuple(evidence_by_tag[tag] for tag in current_tags)
        return verified

    @staticmethod
    async def _persist_training(session, plan: LearningPlan, items: tuple[RecommendedProblem, ...]):
        session.add(plan)
        await session.flush()
        for position, item in enumerate(items):
            session.add(
                LearningPlanItem(
                    id=uuid4(),
                    plan_id=plan.id,
                    position=position,
                    problem_id=item.problem_id,
                    version_id=item.problem_version_id,
                    snapshot=item.model_dump(mode="json"),
                    note="",
                )
            )
        await session.flush()

    @staticmethod
    async def saved_agent_plan_id(session, principal, run_id):
        return await session.scalar(
            select(AgentPlanLinkRow.plan_id)
            .join(LearningPlan, LearningPlan.id == AgentPlanLinkRow.plan_id)
            .where(AgentPlanLinkRow.run_id == run_id, LearningPlan.owner_id == principal.account_id)
        )

    async def saved_agent_plan(self, session, principal, run_id):
        plan_id = await self.saved_agent_plan_id(session, principal, run_id)
        return None if plan_id is None else await self._detail(session, principal, plan_id)

    async def save_agent_plan(
        self,
        session,
        principal,
        run_id,
        draft: FocusedTrainingResult | PeriodicReviewResult,
        config: FocusedTrainingParameters | PeriodicReviewParameters,
    ) -> TrainingDetail:
        items = draft.items
        if not 1 <= len(items) <= 10:
            raise NoCandidates("no available matching problems")
        ids = {item.problem_version_id for item in items}
        if len(ids) != len(items) or len({item.problem_id for item in items}) != len(items):
            raise LearningUnavailable("invalid duplicate training selection")
        current = await problems.learning_selected(session, ids)
        if set(current) != ids:
            raise LearningUnavailable("recommendation changed; regenerate")

        cover_each_goal = False
        allowed_difficulties = ()
        if isinstance(draft, FocusedTrainingResult) and isinstance(
            config, FocusedTrainingParameters
        ):
            title = "专项训练"
            if draft.training_set is not None:
                title = draft.training_set.title.strip()
                config = draft.training_set.parameters_for(config)
            tags = config.tags
            goals = set(tags)
            cover_each_goal = config.cover_each_goal and bool(goals)
            levels = ("easy", "medium", "hard")
            allowed = levels[
                levels.index(config.minimum_difficulty) : levels.index(config.maximum_difficulty)
                + 1
            ]
            allowed_difficulties = allowed
            difficulty = config.minimum_difficulty if len(allowed) == 1 else None
            if any(
                candidate.difficulty not in allowed
                or not matches_goals(candidate.tags, goals, cover_each_goal)
                for candidate in current.values()
            ):
                raise LearningUnavailable("recommendation no longer matches its skill")
            if cover_each_goal and draft.goal_coverage != goal_coverage(
                tags, (candidate.tags for candidate in current.values())
            ):
                raise LearningUnavailable("training goal coverage changed; regenerate")
            source_evidence = ()
            schedule = FocusedTrainingSchedule(goal=config.goal, daily_minutes=config.daily_minutes)
        elif isinstance(draft, PeriodicReviewResult) and isinstance(
            config, PeriodicReviewParameters
        ):
            title, tags, difficulty = "阶段复习", draft.tags, None
            if any(not set(tags).issubset(candidate.tags) for candidate in current.values()):
                raise LearningUnavailable("review selection no longer matches its topics")
            source_evidence = draft.evidence
            schedule = PeriodicReviewSchedule(
                goal=config.stage_goal,
                cycle_days=config.cycle_days,
                sessions_per_week=config.sessions_per_week,
                available_minutes=draft.available_minutes,
            )
        else:
            raise LearningUnavailable("training selection does not match its skill")

        practice = await records.learning_practice(session, principal, ids, as_of=datetime.now(UTC))
        accepted = {version for version, dates in practice.items() if dates.last_accepted_at}
        verified = await self._verify_prerequisites(session, principal, current, items)
        snapshots = []
        for item in items:
            selected = current[item.problem_version_id]
            if selected.problem_id != item.problem_id:
                raise LearningUnavailable("recommendation no longer matches its problem")
            snapshots.append(
                RecommendedProblem(
                    problem_id=selected.problem_id,
                    problem_version_id=selected.version_id,
                    slug=selected.slug,
                    title=selected.title,
                    tags=selected.tags,
                    difficulty=selected.difficulty,
                    metadata_revision=selected.metadata_revision or None,
                    previously_accepted=selected.version_id in accepted,
                    reasons=(item.objective,)
                    + (
                        (feedback_reason(item.feedback_evidence),) if item.feedback_evidence else ()
                    ),
                    feedback_evidence=item.feedback_evidence,
                    timing=item.timing,
                    prerequisites=verified[item.problem_version_id],
                    estimated_minutes=item.estimated_minutes,
                    evidence=tuple(
                        e for e in source_evidence if e.problem_version_id == selected.version_id
                    ),
                )
            )

        parameters = StoredTrainingParameters(
            count=len(items),
            tags=tags,
            difficulty=difficulty,
            cover_each_goal=cover_each_goal,
            schedule=schedule,
            allowed_difficulties=allowed_difficulties,
            ranking_profile=config.ranking_profile,
        )
        rule_version = AGENT_PLAN_RULE_VERSION
        if any(
            item.timing is not None and item.timing.first_acceptance_kind == "assisted"
            for item in items
        ):
            rule_version = AGENT_ASSISTED_REVIEW_RULE_VERSION
        elif parameters.ranking_profile is not None:
            rule_version = AGENT_WEIGHTED_RULE_VERSION
        elif cover_each_goal:
            rule_version = AGENT_COVERAGE_RULE_VERSION
        elif any(verified.values()):
            rule_version = AGENT_PREREQUISITE_RULE_VERSION
        elif any(item.timing is not None for item in items):
            rule_version = AGENT_TIMING_RULE_VERSION
        elif any(item.feedback_evidence is not None for item in items):
            rule_version = AGENT_FEEDBACK_RULE_VERSION
        plan = LearningPlan(
            id=uuid4(),
            owner_id=principal.account_id,
            idempotency_key=uuid4(),
            request_digest=hashlib.sha256(
                draft.model_dump_json(exclude={"model_hint", "model_status"}).encode()
            ).hexdigest(),
            title=title,
            rule_version=rule_version,
            parameters=parameters.model_dump(mode="json"),
        )
        await self._persist_training(session, plan, tuple(snapshots))
        session.add(AgentPlanLinkRow(run_id=run_id, plan_id=plan.id))
        return await self._detail(session, principal, plan.id)

    @staticmethod
    async def _owned_plan(session, principal, plan_id):
        return await session.scalar(
            select(LearningPlan).where(
                LearningPlan.id == plan_id, LearningPlan.owner_id == principal.account_id
            )
        )

    async def _detail(self, session, principal, plan_id):
        plan = await self._owned_plan(session, principal, plan_id)
        if plan is None:
            raise LearningUnavailable("plan unavailable")
        rows = (
            await session.scalars(
                select(LearningPlanItem)
                .where(LearningPlanItem.plan_id == plan.id)
                .order_by(LearningPlanItem.position)
            )
        ).all()
        ids = {r.version_id for r in rows}
        current = await problems.learning_versions(session, ids)
        now = datetime.now(UTC)
        progress = await records.learning_progress(
            session, principal, ids, since=plan.created_at, as_of=now
        )
        snapshots = await visible_training_snapshots(session, principal, plan, rows, now)
        evaluations = await session.scalars(
            select(TrainingFeedbackRow).where(
                TrainingFeedbackRow.owner_id == principal.account_id,
                TrainingFeedbackRow.plan_id == plan.id,
            )
        )
        feedback = {
            row.item_id: TrainingFeedback(rating=row.rating, rated_at=row.rated_at)
            for row in evaluations
        }
        published = await session.scalar(
            select(TrainingPublication.id).where(
                TrainingPublication.source_plan_id == plan.id,
                TrainingPublication.team_id.is_(None),
                TrainingPublication.status == "published",
            )
        )
        publication_maximum = None
        if plan.publication_id is not None:
            publication_maximum = await session.scalar(
                select(TrainingPublication.max_hint_level).where(
                    TrainingPublication.id == plan.publication_id
                )
            )
        return self._project(
            plan, rows, snapshots, current, progress, feedback, published, publication_maximum
        )

    @staticmethod
    def _project(
        plan,
        rows,
        snapshots,
        current,
        progress,
        feedback=None,
        official_publication_id=None,
        publication_maximum=None,
    ):
        feedback = {} if feedback is None else feedback
        items = tuple(
            TrainingItem(
                **snapshot.model_dump(),
                id=r.id,
                position=r.position,
                note=r.note,
                feedback=feedback.get(r.id),
                progress=progress[r.version_id].status
                if r.version_id in progress
                else "not_started",
                progress_evidence=tuple(evidence(e) for e in progress[r.version_id].evidence)
                if r.version_id in progress
                else (),
                available=r.version_id in current and current[r.version_id].available,
                is_current_version=r.version_id in current
                and current[r.version_id].is_current_version,
            )
            for r, snapshot in zip(rows, snapshots, strict=True)
        )
        stored = StoredTrainingParameters.model_validate(plan.parameters)
        parameters = stored.selection()
        return TrainingDetail(
            id=plan.id,
            title=plan.title,
            created_at=plan.created_at,
            rule_version=plan.rule_version,
            item_count=len(items),
            completed_count=sum(i.progress == "completed" for i in items),
            is_public=plan.is_public,
            parameters=parameters,
            items=items,
            goal_coverage=goal_coverage(parameters.tags, (item.tags for item in items))
            if parameters.cover_each_goal and parameters.tags
            else None,
            schedule=stored.schedule,
            previous_plan_id=stored.previous_plan_id,
            official_publication_id=official_publication_id,
            max_hint_level=plan.max_hint_level,
            publication_max_hint_level=publication_maximum,
        )

    async def set_hint_ceiling(self, principal, plan_id, policy: LearningHintCeiling, identity):
        async with self.sessions.begin() as session:
            await identity.require_active_session(session, principal)
            shared_maximum = (
                select(TrainingPublication.max_hint_level)
                .where(TrainingPublication.id == LearningPlan.publication_id)
                .scalar_subquery()
            )
            maximum = await session.scalar(
                update(LearningPlan)
                .where(LearningPlan.id == plan_id, LearningPlan.owner_id == principal.account_id)
                .values(max_hint_level=func.least(policy.max_hint_level, shared_maximum))
                .returning(LearningPlan.max_hint_level)
            )
            if maximum is None:
                raise LearningUnavailable("training unavailable")
            return LearningHintCeiling(max_hint_level=maximum)

    async def detail(self, principal, plan_id):
        async with self.sessions() as session:
            return await self._detail(session, principal, plan_id)

    async def set_visibility(
        self, principal: Principal, plan_id: UUID, body: TrainingVisibility
    ) -> TrainingVisibility:
        async with self.sessions.begin() as session:
            plan = await session.scalar(
                select(LearningPlan)
                .where(LearningPlan.id == plan_id, LearningPlan.owner_id == principal.account_id)
                .with_for_update()
            )
            if plan is None:
                raise TrainingSourceUnavailable("training unavailable")
            if body.is_public and not plan.is_public:
                await self._publication_problems(session, await plan_versions(session, plan.id))
            if plan.is_public != body.is_public:
                plan.is_public = body.is_public
                plan.updated_at = func.now()
        return body

    async def public_page(self, *, search: str, offset: int, limit: int):
        async with self.sessions() as session:
            return await public_training_page(session, search=search, offset=offset, limit=limit)

    async def public_detail(self, plan_id: UUID):
        async with self.sessions() as session:
            return await public_training_detail(session, plan_id)

    async def save_public(self, principal: Principal, plan_id: UUID) -> TrainingSummary:
        async with self.sessions.begin() as session:
            source = await session.scalar(
                select(LearningPlan)
                .where(
                    LearningPlan.id == plan_id,
                    LearningPlan.is_public,
                    LearningPlan.owner_id.in_(enabled_account_ids()),
                )
                .with_for_update(read=True)
            )
            if source is None:
                raise TrainingSourceUnavailable("public training unavailable")

            request_id = uuid5(source.id, "community-training-save")
            digest = hashlib.sha256(f"community-training-save:{source.id}".encode()).hexdigest()
            await _lock_training_request(session, principal.account_id, request_id)
            plan = await session.scalar(
                select(LearningPlan).where(
                    LearningPlan.owner_id == principal.account_id,
                    LearningPlan.idempotency_key == request_id,
                )
            )
            if plan is None:
                versions = await plan_versions(session, source.id)
                current = await self._publication_problems(session, versions)
                plan = LearningPlan(
                    id=uuid4(),
                    owner_id=principal.account_id,
                    idempotency_key=request_id,
                    request_digest=digest,
                    title=source.title,
                    rule_version="community-training-v1",
                    parameters=StoredTrainingParameters(count=len(versions)).model_dump(
                        mode="json"
                    ),
                )
                await self._persist_training(
                    session, plan, self._public_snapshots(versions, current)
                )
            elif plan.request_digest != digest:
                raise IdempotencyConflict("practice request conflicts")
            detail = await self._detail(session, principal, plan.id)
            return TrainingSummary(**detail.model_dump(include=set(TrainingSummary.model_fields)))

    async def publish_official(
        self, principal: Principal, plan_id: UUID, identity: AdministrationPort
    ) -> TrainingPublicationDetail:
        async with self.sessions.begin() as session:
            await identity.require_administrator(session, principal)
            return await self._publish(session, principal, plan_id, None)

    async def publish_team(
        self, principal: Principal, team_id: UUID, plan_id: UUID, identity: ActiveSessionPort
    ) -> TrainingPublicationDetail:
        async with self.sessions.begin() as session:
            await require_team_role(session, identity, principal, team_id, captain=True)
            return await self._publish(session, principal, plan_id, team_id)

    async def _publish(
        self, session, principal: Principal, plan_id: UUID, team_id: UUID | None
    ) -> TrainingPublicationDetail:
        await _lock_training_request(session, principal.account_id, plan_id)
        plan = await self._owned_plan(session, principal, plan_id)
        if plan is None:
            raise TrainingSourceUnavailable("source training unavailable")
        publication = await session.scalar(
            select(TrainingPublication)
            .where(
                TrainingPublication.source_plan_id == plan.id,
                TrainingPublication.team_id == team_id,
            )
            .with_for_update(read=True)
        )
        if publication is None:
            versions = await plan_versions(session, plan.id)
            await self._publication_problems(session, versions)
            published_at = datetime.now(UTC)
            publication = TrainingPublication(
                id=uuid4(),
                source_plan_id=plan.id,
                title=plan.title,
                team_id=team_id,
                created_at=published_at,
                published_at=published_at,
                max_hint_level=plan.max_hint_level,
            )
            session.add(publication)
            await session.flush()
            await self._insert_publication_items(session, publication.id, versions)
        if publication.status != "published":
            raise LearningUnavailable("training publication is no longer published")
        return await self._publication_detail(session, publication)

    @staticmethod
    async def _insert_publication_items(session, training_id, versions):
        session.add_all(
            TrainingPublicationItemRow(training_id=training_id, version_id=version, position=i)
            for i, version in enumerate(versions)
        )
        await session.flush()

    @staticmethod
    async def _publication_problems(session, version_ids: tuple[UUID, ...]):
        current = await problems.learning_selected(session, set(version_ids), current_only=False)
        if (
            not version_ids
            or len(current) != len(version_ids)
            or len({problem.problem_id for problem in current.values()}) != len(version_ids)
            or any(not problem.available for problem in current.values())
        ):
            raise LearningUnavailable("training includes unavailable problems")
        return current

    @staticmethod
    async def _publication_items(session, training_id: UUID):
        return tuple(
            await session.scalars(
                select(TrainingPublicationItemRow)
                .where(TrainingPublicationItemRow.training_id == training_id)
                .order_by(TrainingPublicationItemRow.position)
            )
        )

    async def _publication_detail(
        self, session, training: TrainingPublication
    ) -> TrainingPublicationDetail:
        rows = await self._publication_items(session, training.id)
        current = await problems.learning_versions(session, {row.version_id for row in rows})
        items = []
        for row in rows:
            problem = current.get(row.version_id)
            if problem is None or not problem.available:
                items.append(TrainingPublicationItem(position=row.position))
            else:
                items.append(
                    TrainingPublicationItem(
                        position=row.position,
                        problem_version_id=problem.version_id,
                        title=problem.title,
                        difficulty=problem.difficulty,
                    )
                )
        return TrainingPublicationDetail(
            id=training.id,
            title=training.title,
            created_at=training.created_at,
            published_at=training.published_at
            if training.published_at != training.created_at
            else None,
            item_count=len(items),
            max_hint_level=training.max_hint_level,
            description=training.description,
            category=training.category,
            difficulty=training.difficulty,
            items=tuple(items),
        )

    @staticmethod
    async def _scoped_publication(
        session, training_id: UUID, team_id: UUID | None, *, manage=False, write=False
    ):
        query = select(TrainingPublication).where(
            TrainingPublication.id == training_id,
            TrainingPublication.team_id == team_id,
            TrainingPublication.status != "deleted"
            if manage
            else TrainingPublication.status == "published",
        )
        publication = await session.scalar(query.with_for_update(read=not write))
        if publication is None:
            raise TrainingSourceUnavailable("training publication unavailable")
        return publication

    @staticmethod
    async def _require_training_manager(session, principal, identity, team_id):
        if team_id is None:
            await identity.require_administrator(session, principal)
        else:
            await require_team_role(session, identity, principal, team_id, captain=True)

    @staticmethod
    def _managed_summary(training, count) -> ManagedTrainingSummary:
        return ManagedTrainingSummary(
            id=training.id,
            title=training.title,
            created_at=training.created_at,
            published_at=training.published_at,
            updated_at=training.updated_at,
            item_count=count,
            published=training.status == "published",
            category=training.category,
            difficulty=training.difficulty,
        )

    async def _managed_detail(self, session, training) -> ManagedTrainingDetail:
        rows = await self._publication_items(session, training.id)
        current = await problems.learning_versions(session, {row.version_id for row in rows})
        items = []
        for row in rows:
            problem = current.get(row.version_id)
            if problem is not None and not problem.available:
                problem = None
            items.append(
                ManagedTrainingItem(
                    position=row.position,
                    selected_version_id=row.version_id,
                    problem_version_id=problem.version_id if problem else None,
                    title=problem.title if problem else None,
                    slug=problem.slug if problem else None,
                    difficulty=problem.difficulty if problem else None,
                )
            )
        return ManagedTrainingDetail(
            **self._managed_summary(training, len(items)).model_dump(),
            description=training.description,
            items=tuple(items),
        )

    async def managed_training_page(
        self, principal, identity, team_id: UUID | None, offset: int
    ) -> ManagedTrainingPage:
        async with self.sessions.begin() as session:
            await self._require_training_manager(session, principal, identity, team_id)
            rows = await self._publication_rows(session, team_id, offset=offset, manage=True)
            return ManagedTrainingPage(
                items=tuple(
                    self._managed_summary(training, count) for training, count in rows[:50]
                ),
                next_offset=offset + 50 if len(rows) > 50 else None,
            )

    async def managed_training(self, principal, identity, team_id, training_id):
        async with self.sessions.begin() as session:
            await self._require_training_manager(session, principal, identity, team_id)
            training = await self._scoped_publication(session, training_id, team_id, manage=True)
            return await self._managed_detail(session, training)

    async def save_managed_training(
        self,
        principal,
        identity,
        team_id: UUID | None,
        training_id: UUID | None,
        body: EditTrainingPublication,
    ) -> ManagedTrainingDetail:
        async with self.sessions.begin() as session:
            await self._require_training_manager(session, principal, identity, team_id)
            versions = body.problem_version_ids
            previous = ()
            if training_id is None:
                training = TrainingPublication(id=uuid4(), team_id=team_id, title=body.title)
                session.add(training)
            else:
                training = await self._scoped_publication(
                    session, training_id, team_id, manage=True, write=True
                )
                previous = tuple(
                    row.version_id for row in await self._publication_items(session, training.id)
                )
            await self._publication_problems(session, versions)
            training.title = body.title
            training.description = body.description
            training.updated_at = datetime.now(UTC)
            if body.published and (training_id is None or training.status != "published"):
                training.published_at = training.updated_at
            training.status = "published" if body.published else "unpublished"
            if isinstance(body, EditOfficialTraining):
                training.category = body.category or None
                training.difficulty = body.difficulty
            if training_id is not None and previous != versions:
                training.exercise_revision += 1
                await session.execute(
                    delete(TrainingPublicationItemRow).where(
                        TrainingPublicationItemRow.training_id == training.id
                    )
                )
            await session.flush()
            if previous != versions:
                await self._insert_publication_items(session, training.id, versions)
            return await self._managed_detail(session, training)

    async def set_managed_training_status(
        self, principal, identity, team_id: UUID | None, training_id: UUID, status: str
    ) -> None:
        async with self.sessions.begin() as session:
            await self._require_training_manager(session, principal, identity, team_id)
            training = await self._scoped_publication(
                session, training_id, team_id, manage=True, write=True
            )
            if status == "published":
                rows = await self._publication_items(session, training.id)
                await self._publication_problems(session, tuple(row.version_id for row in rows))
            if training.status != status:
                training.status = status
                training.updated_at = datetime.now(UTC)
                if status == "published":
                    training.published_at = training.updated_at

    async def official_detail(self, training_id: UUID) -> TrainingPublicationDetail:
        async with self.sessions() as session:
            publication = await self._scoped_publication(session, training_id, None)
            return await self._publication_detail(session, publication)

    async def team_training_detail(
        self, principal: Principal, team_id: UUID, training_id: UUID, identity: ActiveSessionPort
    ) -> TrainingPublicationDetail:
        async with self.sessions.begin() as session:
            await require_team_role(session, identity, principal, team_id)
            publication = await self._scoped_publication(session, training_id, team_id)
            return await self._publication_detail(session, publication)

    async def team_review(
        self, principal: Principal, team_id: UUID, training_id: UUID, identity: ActiveSessionPort
    ) -> TeamTrainingReview:
        async with self.sessions.begin() as session:
            await require_team_role(session, identity, principal, team_id, captain=True)
            publication = await self._scoped_publication(session, training_id, team_id)
            rows = await self._publication_items(session, publication.id)
            return await team_training_review(session, team_id, publication.id, rows)

    async def official_page(self) -> TrainingPublicationPage:
        async with self.sessions() as session:
            return await self._publication_page(session, None)

    async def team_training_page(
        self, principal: Principal, team_id: UUID, identity: ActiveSessionPort
    ) -> TrainingPublicationPage:
        async with self.sessions.begin() as session:
            await require_team_role(session, identity, principal, team_id)
            return await self._publication_page(session, team_id)

    @staticmethod
    async def _publication_rows(session, team_id, *, offset=0, manage=False):
        item_count = (
            select(func.count())
            .where(TrainingPublicationItemRow.training_id == TrainingPublication.id)
            .scalar_subquery()
        )
        order = TrainingPublication.updated_at if manage else TrainingPublication.published_at
        return (
            await session.execute(
                select(TrainingPublication, item_count)
                .where(
                    TrainingPublication.team_id == team_id,
                    TrainingPublication.status != "deleted"
                    if manage
                    else TrainingPublication.status == "published",
                )
                .order_by(order.desc(), TrainingPublication.id.desc())
                .offset(offset)
                .limit(51)
            )
        ).all()

    async def _publication_page(self, session, team_id: UUID | None) -> TrainingPublicationPage:
        rows = await self._publication_rows(session, team_id)
        return TrainingPublicationPage(
            items=tuple(
                TrainingPublicationSummary(
                    id=training.id,
                    title=training.title,
                    created_at=training.created_at,
                    published_at=training.published_at,
                    item_count=count,
                )
                for training, count in rows[:50]
            ),
            truncated=len(rows) > 50,
        )

    async def start_official(
        self, principal: Principal, training_id: UUID, identity: ActiveSessionPort
    ) -> TrainingDetail:
        async with self.sessions.begin() as session:
            await identity.require_active_session(session, principal)
            publication = await self._scoped_publication(session, training_id, None)
            return await self._start_publication(session, principal, publication)

    async def start_team_training(
        self, principal: Principal, team_id: UUID, training_id: UUID, identity: ActiveSessionPort
    ) -> TrainingDetail:
        async with self.sessions.begin() as session:
            await require_team_role(session, identity, principal, team_id)
            publication = await self._scoped_publication(session, training_id, team_id)
            return await self._start_publication(session, principal, publication)

    @staticmethod
    def _practice_identity(publication: TrainingPublication) -> tuple[UUID, str]:
        kind = "official-training" if publication.team_id is None else "team-training"
        practice = f"{kind}-practice"
        # Preserve existing copies when an administrator revises the exercises.
        if publication.exercise_revision > 1:
            practice = f"{practice}:{publication.exercise_revision}"
        return uuid5(publication.id, practice), hashlib.sha256(
            f"{practice}:{publication.id}".encode()
        ).hexdigest()

    async def practice_instance(
        self, principal: Principal, source_id: UUID, *, community: bool
    ) -> UUID | None:
        async with self.sessions() as session:
            if community:
                request_id = uuid5(source_id, "community-training-save")
                digest = hashlib.sha256(f"community-training-save:{source_id}".encode()).hexdigest()
            else:
                publication = await session.get(TrainingPublication, source_id)
                if publication is None:
                    return None
                request_id, digest = self._practice_identity(publication)
            return await session.scalar(
                select(LearningPlan.id).where(
                    LearningPlan.owner_id == principal.account_id,
                    LearningPlan.idempotency_key == request_id,
                    LearningPlan.request_digest == digest,
                )
            )

    async def _start_publication(
        self, session, principal: Principal, publication: TrainingPublication
    ) -> TrainingDetail:
        practice_kind = "official-training" if publication.team_id is None else "team-training"
        request_id, request_digest = self._practice_identity(publication)
        await _lock_training_request(session, principal.account_id, request_id)
        existing = await session.scalar(
            select(LearningPlan).where(
                LearningPlan.owner_id == principal.account_id,
                LearningPlan.idempotency_key == request_id,
            )
        )
        if existing is not None:
            if existing.request_digest != request_digest:
                raise IdempotencyConflict("practice request conflicts")
            return await self._detail(session, principal, existing.id)
        rows = await self._publication_items(session, publication.id)
        versions = tuple(row.version_id for row in rows)
        current = await self._publication_problems(session, versions)
        parameters = StoredTrainingParameters(count=len(versions))
        plan = LearningPlan(
            id=uuid4(),
            owner_id=principal.account_id,
            idempotency_key=request_id,
            request_digest=request_digest,
            title=publication.title,
            rule_version=f"{practice_kind}-v1",
            publication_id=publication.id,
            max_hint_level=publication.max_hint_level,
            parameters=parameters.model_dump(mode="json"),
        )
        await self._persist_training(session, plan, self._public_snapshots(versions, current))
        return await self._detail(session, principal, plan.id)

    @staticmethod
    def _public_snapshots(versions, current) -> tuple[RecommendedProblem, ...]:
        return tuple(
            RecommendedProblem(
                problem_id=problem.problem_id,
                problem_version_id=problem.version_id,
                slug=problem.slug,
                title=problem.title,
                tags=problem.tags,
                difficulty=problem.difficulty,
                metadata_revision=problem.metadata_revision or None,
                previously_accepted=False,
                reasons=(),
                evidence=(),
            )
            for problem in (current[version] for version in versions)
        )

    async def page(self, principal):
        async with self.sessions() as session:
            plans = (
                await session.scalars(
                    select(LearningPlan)
                    .where(LearningPlan.owner_id == principal.account_id)
                    .order_by(LearningPlan.created_at.desc(), LearningPlan.id)
                    .limit(51)
                )
            ).all()
            truncated = len(plans) > 50
            plans = plans[:50]
            if not plans:
                return TrainingPage(items=())
            versions = problems.learning_version_labels()
            rows = (
                await session.execute(
                    select(
                        LearningPlanItem.id,
                        LearningPlanItem.plan_id,
                        LearningPlanItem.version_id,
                        versions.c.available.is_(True).label("available"),
                    )
                    .select_from(LearningPlanItem)
                    .outerjoin(versions, versions.c.id == LearningPlanItem.version_id)
                    .where(LearningPlanItem.plan_id.in_([p.id for p in plans]))
                    .order_by(LearningPlanItem.position)
                )
            ).all()
            by_plan = {p.id: [] for p in plans}
            for row in rows:
                by_plan[row.plan_id].append(row)
            activity = await records.learning_item_activity(
                session,
                principal,
                tuple(
                    (item.id, item.version_id, plan.created_at)
                    for plan in plans
                    for item in by_plan[plan.id]
                ),
                as_of=datetime.now(UTC),
            )
            summaries = []
            resume = None
            for plan in plans:
                items = by_plan[plan.id]
                summaries.append(
                    TrainingSummary(
                        id=plan.id,
                        title=plan.title,
                        created_at=plan.created_at,
                        rule_version=plan.rule_version,
                        item_count=len(items),
                        completed_count=sum(activity.get(item.id, False) for item in items),
                        is_public=plan.is_public,
                    )
                )
                if resume is None:
                    remaining = [
                        item
                        for item in items
                        if item.available and not activity.get(item.id, False)
                    ]
                    if remaining:
                        target = next(
                            (item for item in remaining if item.id in activity),
                            remaining[0],
                        )
                        resume = TrainingResume(
                            training_id=plan.id, problem_version_id=target.version_id
                        )
            return TrainingPage(
                truncated=truncated,
                resume=resume,
                items=tuple(summaries),
            )

    @staticmethod
    async def _locked_item(session, principal, plan_id, item_id) -> LearningPlanItem:
        row = await session.scalar(
            select(LearningPlanItem)
            .join(LearningPlan)
            .where(
                LearningPlan.owner_id == principal.account_id,
                LearningPlan.id == plan_id,
                LearningPlanItem.id == item_id,
            )
            .with_for_update(of=LearningPlanItem)
        )
        if row is None:
            raise LearningUnavailable("plan item unavailable")
        return row

    async def notes(
        self, principal: Principal, *, search: str, after: str | None, limit: int
    ) -> PersonalNotePage:
        async with self.sessions() as session:
            return await personal_notes(
                session, principal.account_id, search=search, after=after, limit=limit
            )

    async def problem_note(self, principal, version_id: UUID) -> ProblemNoteView:
        async with self.sessions() as session:
            row = await session.get(ProblemNote, (principal.account_id, version_id))
            if row is not None:
                return ProblemNoteView(
                    problem_version_id=version_id, note=row.note, updated_at=row.updated_at
                )
            versions = await problems.learning_versions(session, {version_id})
            if version_id not in versions or not versions[version_id].available:
                raise LearningUnavailable("problem note unavailable")
            return ProblemNoteView(problem_version_id=version_id, note="", updated_at=None)

    async def save_problem_note(self, principal, version_id: UUID, note: str) -> ProblemNoteView:
        owner = principal.account_id
        async with self.sessions.begin() as session:
            versions = await problems.learning_versions(session, {version_id})
            if version_id not in versions or not versions[version_id].available:
                existing = await session.get(ProblemNote, (owner, version_id), with_for_update=True)
                if existing is None:
                    raise LearningUnavailable("problem note unavailable")
            if not note:
                await session.execute(
                    delete(ProblemNote).where(
                        ProblemNote.owner_id == owner, ProblemNote.version_id == version_id
                    )
                )
                return ProblemNoteView(problem_version_id=version_id, note="", updated_at=None)
            update = insert(ProblemNote).values(owner_id=owner, version_id=version_id, note=note)
            saved = update.on_conflict_do_update(
                index_elements=[ProblemNote.owner_id, ProblemNote.version_id],
                set_={"note": update.excluded.note, "updated_at": func.clock_timestamp()},
            ).returning(ProblemNote.note, ProblemNote.updated_at)
            value, updated_at = (await session.execute(saved)).one()
            return ProblemNoteView(problem_version_id=version_id, note=value, updated_at=updated_at)

    async def note(self, principal, plan_id, item_id, body):
        async with self.sessions.begin() as session:
            row = await self._locked_item(session, principal, plan_id, item_id)
            row.note = body.note
            await session.flush()
            return await self._detail(session, principal, plan_id)

    async def rate(self, principal, plan_id, item_id, body):
        async with self.sessions.begin() as session:
            row = await self._locked_item(session, principal, plan_id, item_id)
            prior = await session.get(TrainingFeedbackRow, item_id)
            if body.rating is None:
                if prior is not None:
                    await session.delete(prior)
            elif prior is None:
                problem = RecommendedProblem.model_validate(row.snapshot)
                session.add(
                    TrainingFeedbackRow(
                        item_id=item_id,
                        owner_id=principal.account_id,
                        plan_id=plan_id,
                        version_id=row.version_id,
                        difficulty=problem.difficulty,
                        tags=list(problem.tags),
                        rating=body.rating,
                        rated_at=func.clock_timestamp(),
                    )
                )
            elif prior.rating != body.rating:
                prior.rating = body.rating
                prior.rated_at = func.clock_timestamp()
            await session.flush()
            return await self._detail(session, principal, plan_id)
