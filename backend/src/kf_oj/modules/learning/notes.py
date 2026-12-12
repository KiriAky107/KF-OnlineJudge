"""Read-only list of the owner's existing problem and training notes."""

from uuid import UUID

from sqlalchemy import Uuid, cast, literal, null, select, tuple_, union_all

from kf_oj.contracts.learning import PersonalNote, PersonalNotePage
from kf_oj.modules.problems.public import learning_version_labels

from .models import LearningPlan, LearningPlanItem, ProblemNote


async def personal_notes(
    session,
    owner_id: UUID,
    *,
    search: str,
    after: str | None,
    limit: int,
    public_only: bool = False,
) -> PersonalNotePage:
    versions = learning_version_labels()
    problem_notes = (
        select(
            literal("problem").label("source"),
            ProblemNote.version_id.label("id"),
            ProblemNote.version_id.label("problem_version_id"),
            versions.c.title.label("problem_title"),
            versions.c.available.label("problem_available"),
            ProblemNote.note,
            cast(null(), Uuid).label("training_id"),
            null().label("training_title"),
        )
        .join(versions, versions.c.id == ProblemNote.version_id)
        .where(ProblemNote.owner_id == owner_id, ProblemNote.note != "")
    )
    training_notes = (
        select(
            literal("training"),
            LearningPlanItem.id,
            LearningPlanItem.version_id,
            LearningPlanItem.snapshot["title"].astext,
            versions.c.available.is_(True),
            LearningPlanItem.note,
            LearningPlan.id,
            LearningPlan.title,
        )
        .select_from(LearningPlan)
        .join(LearningPlanItem, LearningPlanItem.plan_id == LearningPlan.id)
        .outerjoin(versions, versions.c.id == LearningPlanItem.version_id)
        .where(LearningPlan.owner_id == owner_id, LearningPlanItem.note != "")
    )
    if public_only:
        problem_notes = problem_notes.where(versions.c.available.is_(True))
        training_notes = training_notes.where(
            LearningPlan.is_public.is_(True), versions.c.available.is_(True)
        )
    notes = union_all(problem_notes, training_notes).subquery()
    query = select(notes).order_by(notes.c.source, notes.c.id).limit(limit + 1)
    if search:
        query = query.where(notes.c.problem_title.icontains(search, autoescape=True))
    if after is not None:
        source, identifier = after.split(":")
        query = query.where(tuple_(notes.c.source, notes.c.id) > (source, UUID(identifier)))
    rows = (await session.execute(query)).mappings().all()
    items = tuple(PersonalNote.model_validate(row) for row in rows[:limit])
    next_after = f"{items[-1].source}:{items[-1].id}" if len(rows) > limit else None
    return PersonalNotePage(items=items, next_after=next_after)
