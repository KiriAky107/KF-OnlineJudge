"""Resolve model arguments against the active chat and owner-scoped read ports."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, cast
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_oj.contracts.judging import Identifier, WireModel
from kf_oj.contracts.learning_model import ActiveChatContext, ReviewResourceName
from kf_oj.contracts.review_tools import ReviewTool
from kf_oj.modules.identity.public import Principal
from kf_oj.modules.learning.agent_tool_policy import reserve_review_evaluation_read
from kf_oj.modules.problems import public as problems
from kf_oj.modules.submissions import public as submissions


class ProblemArguments(WireModel):
    problem_version_id: Identifier | None = None


class LatestSubmissionsArguments(ProblemArguments):
    limit: Annotated[int, Field(strict=True, ge=1, le=20)] = 5


class SubmissionArguments(WireModel):
    submission_id: Identifier | None = None


class TrainingArguments(WireModel):
    training_id: Identifier | None = None


async def _training_progress(db: AsyncSession, principal: Principal, training_id: UUID | None):
    training = await db.scalar(
        select(func.kf_learning_mcp_training(principal.account_id, training_id))
    )
    if training is None:
        if training_id is not None:
            raise LookupError
        return None
    items = training.pop("problems")
    progress = await submissions.visible_learning_progress(
        db,
        principal,
        {UUID(item["problem_version_id"]) for item in items},
        since=datetime.fromisoformat(training.pop("started_at")),
        as_of=datetime.now(UTC),
    )
    remaining = []
    for item in items:
        status = progress[UUID(item["problem_version_id"])].status
        if status != "completed":
            remaining.append({**item, "progress": status})
    return {
        **training,
        "completed_count": len(items) - len(remaining),
        "item_count": len(items),
        "remaining_problems": remaining,
    }


def chat_resources(
    sessions,
    principal: Principal,
    *,
    problem_version_id: UUID | None,
    submission_id: UUID | None,
    training_id: UUID | None,
    latest_across_problems: bool,
    private_submissions: bool,
    verify: Callable[[AsyncSession], Awaitable[None]],
    verify_submission: Callable[[AsyncSession, UUID | None, bool], Awaitable[None]],
    remember: Callable[[AsyncSession, ActiveChatContext], Awaitable[None]],
    read_source: submissions.ReviewSourceReader | None,
    submission_reads: set[tuple[UUID | None, bool]],
) -> dict[ReviewResourceName, ReviewTool]:
    def version_for(args: BaseModel) -> UUID:
        version = cast(ProblemArguments, args).problem_version_id or problem_version_id
        if version is None:
            raise LookupError
        return version

    def tool[Args: BaseModel](
        args: type[Args],
        load: Callable[
            [AsyncSession, Args], Awaitable[tuple[dict | None, ActiveChatContext | None]]
        ],
    ) -> ReviewTool:
        async def read(arguments: BaseModel) -> dict | None:
            nonlocal problem_version_id, submission_id
            async with sessions.begin() as db:
                await verify(db)
                result, context = await load(db, cast(Args, arguments))
                if context is not None:
                    await remember(db, context)
            if context is not None:
                if (
                    context.submission_id is not None
                    or context.problem_version_id != problem_version_id
                ):
                    submission_id = context.submission_id
                problem_version_id = context.problem_version_id
            return result

        return ReviewTool(args, read)

    async def statement(db, args):
        version = version_for(args)
        content = await problems.learning_problem_content(db, version, samples=False)
        if content is None:
            raise LookupError
        return content, ActiveChatContext(problem_version_id=version)

    async def samples(db, args):
        version = version_for(args)
        content = await problems.learning_problem_content(db, version, samples=True)
        if content is None:
            raise LookupError
        return (content if content["samples"] else None), ActiveChatContext(
            problem_version_id=version
        )

    async def note(db, args):
        version = version_for(args)
        if not await problems.learning_problem_is_public(db, version):
            raise LookupError
        content = await db.scalar(select(func.kf_learning_mcp_note(principal.account_id, version)))
        return content, ActiveChatContext(problem_version_id=version)

    async def training(db, args):
        return await _training_progress(db, principal, args.training_id or training_id), None

    async def latest(db, args):
        version = args.problem_version_id or (
            None if latest_across_problems else problem_version_id
        )
        await verify_submission(db, version, False)
        if version is not None and not await problems.learning_problem_is_public(db, version):
            raise LookupError
        records = await submissions.latest_owned_submissions(db, principal, version, args.limit)
        if records:
            submission_reads.add((version, False))
            newest = records[0]
            return {"submissions": records}, ActiveChatContext(
                problem_version_id=UUID(newest["problem_version_id"]),
                submission_id=UUID(newest["submission_id"]),
            )
        return None, None

    async def detail(db, args):
        target = args.submission_id or submission_id
        if target is None:
            raise LookupError

        async def authorize(version: UUID) -> None:
            await verify_submission(db, version, True)
            if not await reserve_review_evaluation_read(db, principal.account_id, version):
                raise PermissionError
            submission_reads.add((version, True))

        result = await submissions.owned_submission_review(
            db, principal, target, authorize=authorize, read_source=read_source
        )
        return result, ActiveChatContext(
            problem_version_id=UUID(result["problem_version_id"]), submission_id=target
        )

    resources = {
        "problem_detail": tool(ProblemArguments, statement),
        "problem_samples": tool(ProblemArguments, samples),
        "problem_note": tool(ProblemArguments, note),
        "training_progress": tool(TrainingArguments, training),
    }
    if private_submissions:
        resources.update(
            latest_submissions=tool(LatestSubmissionsArguments, latest),
            submission_detail=tool(SubmissionArguments, detail),
        )
    return resources
