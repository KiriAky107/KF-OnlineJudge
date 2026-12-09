"""Public projections of shared personal training plans."""

from uuid import UUID

from sqlalchemy import func, or_, select

from kf_oj.contracts.learning import (
    PublicTrainingDetail,
    PublicTrainingListing,
    PublicTrainingPage,
    PublicTrainingProblem,
    PublicTrainingSummary,
)
from kf_oj.modules.identity.public import public_accounts
from kf_oj.modules.problems.public import learning_versions

from .models import LearningPlan, LearningPlanItem
from .public import TrainingSourceUnavailable

MAX_PUBLIC_TRAINING_OFFSET = 10_000


def _catalog():
    authors = public_accounts()
    count = (
        select(func.count())
        .where(LearningPlanItem.plan_id == LearningPlan.id)
        .correlate(LearningPlan)
        .scalar_subquery()
    )
    return (
        select(
            LearningPlan.id,
            LearningPlan.title,
            LearningPlan.created_at,
            LearningPlan.updated_at,
            count.label("item_count"),
            authors.c.username.label("author_username"),
            authors.c.nickname.label("author_nickname"),
        )
        .join(authors, authors.c.id == LearningPlan.owner_id)
        .where(LearningPlan.is_public)
    ), authors


async def public_training_page(session, *, search: str, offset: int, limit: int):
    query, authors = _catalog()
    if search:
        query = query.where(
            or_(
                LearningPlan.title.icontains(search, autoescape=True),
                authors.c.username.icontains(search, autoescape=True),
                authors.c.nickname.icontains(search, autoescape=True),
            )
        )
    rows = (
        (
            await session.execute(
                query.order_by(LearningPlan.created_at.desc(), LearningPlan.id)
                .offset(offset)
                .limit(limit + 1)
            )
        )
        .mappings()
        .all()
    )
    end = offset + limit
    return PublicTrainingPage(
        items=tuple(PublicTrainingSummary.model_validate(row) for row in rows[:limit]),
        next_offset=end if len(rows) > limit and end <= MAX_PUBLIC_TRAINING_OFFSET else None,
    )


async def public_trainings_by_owner(session, owner_id: UUID) -> tuple[PublicTrainingListing, ...]:
    query, _ = _catalog()
    rows = (
        await session.execute(
            query.where(LearningPlan.owner_id == owner_id)
            .order_by(LearningPlan.created_at.desc(), LearningPlan.id)
            .limit(50)
        )
    ).mappings()
    return tuple(
        PublicTrainingListing(
            id=row.id, title=row.title, item_count=row.item_count, created_at=row.created_at
        )
        for row in rows
    )


async def plan_versions(session, plan_id: UUID) -> tuple[UUID, ...]:
    return tuple(
        await session.scalars(
            select(LearningPlanItem.version_id)
            .where(LearningPlanItem.plan_id == plan_id)
            .order_by(LearningPlanItem.position)
        )
    )


async def public_training_detail(session, plan_id: UUID):
    query, _ = _catalog()
    row = (await session.execute(query.where(LearningPlan.id == plan_id))).mappings().one_or_none()
    if row is None:
        raise TrainingSourceUnavailable("public training unavailable")
    versions = await plan_versions(session, plan_id)
    current = await learning_versions(session, set(versions))
    items = []
    for position, version_id in enumerate(versions):
        problem = current.get(version_id)
        if problem is None or not problem.available:
            items.append(PublicTrainingProblem(position=position))
        else:
            items.append(
                PublicTrainingProblem(
                    position=position,
                    version_id=version_id,
                    slug=problem.slug,
                    title=problem.title,
                    difficulty=problem.difficulty,
                    tags=problem.tags,
                )
            )
    return PublicTrainingDetail(**row, items=tuple(items))
