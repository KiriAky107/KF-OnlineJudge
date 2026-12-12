"""Public read projections shared by list, detail and mutation confirmations."""

from uuid import UUID

from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from kf_oj.contracts.community import (
    DEFAULT_TAGS,
    DiscussionComment,
    DiscussionCommentsPage,
    DiscussionDetail,
    DiscussionKind,
    DiscussionPage,
    DiscussionSort,
    DiscussionSummary,
    DiscussionTagOptions,
)
from kf_oj.modules.identity.public import public_accounts
from kf_oj.modules.problems.public import public_version_titles

from .models import CommentLike
from .models import DiscussionPost as Post
from .models import DiscussionReply as Reply

_PAGE_SIZE = 20


class ResourceUnavailable(ValueError):
    pass


def _visible_posts(query, public):
    return query.outerjoin(public, public.c.id == Post.problem_version_id).where(
        Post.hidden_at.is_(None), or_(Post.problem_version_id.is_(None), public.c.id.is_not(None))
    )


def _posts(*, detail=False):
    authors = public_accounts()
    public = public_version_titles().subquery()
    visible_comments = (
        select(func.count())
        .select_from(Reply)
        .where(Reply.post_id == Post.id, Reply.hidden_at.is_(None))
        .correlate(Post)
    )
    query = select(
        Post.id,
        Post.problem_version_id,
        public.c.slug.label("problem_code"),
        public.c.title.label("problem_title"),
        Post.kind,
        Post.title,
        Post.tags,
        Post.author_id,
        Post.author_name,
        authors.c.nickname.label("author_nickname"),
        authors.c.avatar_id,
        Post.created_at,
        Post.updated_at,
        Post.revision,
        visible_comments.scalar_subquery().label("comment_count"),
        visible_comments.join(CommentLike, CommentLike.comment_id == Reply.id)
        .scalar_subquery()
        .label("like_count"),
    )
    if detail:
        query = query.add_columns(Post.body)
    return _visible_posts(
        query.select_from(Post).outerjoin(authors, authors.c.id == Post.author_id), public
    )


async def visible_post_titles(db: AsyncSession, post_ids: set[UUID]) -> dict[UUID, str]:
    query = _visible_posts(
        select(Post.id, Post.title).where(Post.id.in_(post_ids)),
        public_version_titles().subquery(),
    )
    return {post_id: title for post_id, title in await db.execute(query)}


async def post_detail(db: AsyncSession, post_id: UUID) -> DiscussionDetail:
    row = (await db.execute(_posts(detail=True).where(Post.id == post_id))).mappings().one_or_none()
    if row is None:
        raise ResourceUnavailable("discussion_unavailable")
    return DiscussionDetail.model_validate(row)


async def posts_page(
    db: AsyncSession,
    search: str,
    kind: DiscussionKind | None,
    problem_version_id: UUID | None,
    offset: int,
    sort: DiscussionSort,
    tag: str | None,
    *,
    author_id: UUID | None = None,
) -> DiscussionPage:
    query = _posts()
    problem_counts = None
    if problem_version_id is not None:
        query = query.where(Post.problem_version_id == problem_version_id)
        # Board totals use the same visibility predicate, independent of search and pagination.
        counts = query.with_only_columns(Post.kind, func.count()).group_by(Post.kind)
        problem_counts = dict((await db.execute(counts)).all())
    if author_id is not None:
        query = query.where(Post.author_id == author_id)
    if kind is not None:
        query = query.where(Post.kind == kind)
    if search:
        query = query.where(Post.title.icontains(search, autoescape=True))
    if tag is not None:
        query = query.where(Post.tags.contains([tag]))
    if sort == "likes":
        query = query.order_by(desc("like_count"))
    query = (
        query.order_by(Post.created_at.desc(), Post.id.desc()).offset(offset).limit(_PAGE_SIZE + 1)
    )
    rows = (await db.execute(query)).mappings().all()
    return DiscussionPage(
        problem_counts=problem_counts,
        items=tuple(DiscussionSummary.model_validate(row) for row in rows[:_PAGE_SIZE]),
        next_offset=offset + _PAGE_SIZE if len(rows) > _PAGE_SIZE else None,
    )


async def tag_options(db: AsyncSession, search: str | None) -> DiscussionTagOptions:
    tags = _visible_posts(
        select(func.unnest(Post.tags).label("tag")).select_from(Post),
        public_version_titles().subquery(),
    ).subquery()
    query = select(tags.c.tag).distinct().where(tags.c.tag.not_in(DEFAULT_TAGS))
    if search is not None:
        query = query.where(tags.c.tag.contains(search, autoescape=True))
    return DiscussionTagOptions(
        matches=tuple(await db.scalars(query.order_by(tags.c.tag).limit(20)))
    )


def _comments(viewer_id: UUID | None):
    child = aliased(Reply)
    target = aliased(Reply)
    authors = public_accounts()
    recipients = public_accounts()
    likes = select(CommentLike.account_id).where(CommentLike.comment_id == Reply.id)
    return (
        select(
            Reply.id,
            Reply.author_id,
            Reply.author_name,
            authors.c.nickname.label("author_nickname"),
            authors.c.avatar_id,
            Reply.body,
            Reply.created_at,
            Reply.updated_at,
            Reply.revision,
            target.author_name.label("reply_to_name"),
            recipients.c.nickname.label("reply_to_nickname"),
            select(func.count())
            .where(child.root_id == Reply.id, child.hidden_at.is_(None))
            .scalar_subquery()
            .label("reply_count"),
            likes.with_only_columns(func.count()).scalar_subquery().label("like_count"),
            likes.where(CommentLike.account_id == viewer_id).exists().label("liked"),
        )
        .select_from(Reply)
        .outerjoin(authors, authors.c.id == Reply.author_id)
        .outerjoin(target, (target.id == Reply.reply_to_id) & target.hidden_at.is_(None))
        .outerjoin(recipients, recipients.c.id == target.author_id)
    )


async def comment_detail(db: AsyncSession, comment_id: UUID, viewer_id: UUID) -> DiscussionComment:
    row = (await db.execute(_comments(viewer_id).where(Reply.id == comment_id))).mappings().one()
    return DiscussionComment.model_validate(row)


async def comments_page(
    db: AsyncSession,
    post_id: UUID,
    offset: int,
    root_id: UUID | None,
    viewer_id: UUID | None,
    sort: DiscussionSort,
) -> DiscussionCommentsPage:
    visible_post = _visible_posts(
        select(Post.id).where(Post.id == post_id), public_version_titles().subquery()
    )
    query = _comments(viewer_id).where(
        Reply.post_id.in_(visible_post), Reply.root_id == root_id, Reply.hidden_at.is_(None)
    )
    if sort == "likes":
        query = query.order_by(desc("like_count"))
    query = (
        query.order_by(Reply.created_at.desc(), Reply.id.desc())
        .offset(offset)
        .limit(_PAGE_SIZE + 1)
    )
    rows = (await db.execute(query)).mappings().all()
    if not rows:
        if await db.scalar(visible_post) is None:
            raise ResourceUnavailable("discussion_unavailable")
        if (
            root_id is not None
            and await db.scalar(
                select(Reply.id).where(
                    Reply.post_id == post_id,
                    Reply.id == root_id,
                    Reply.root_id.is_(None),
                    Reply.hidden_at.is_(None),
                )
            )
            is None
        ):
            raise ResourceUnavailable("comment_unavailable")
    return DiscussionCommentsPage(
        items=tuple(DiscussionComment.model_validate(row) for row in rows[:_PAGE_SIZE]),
        next_offset=offset + _PAGE_SIZE if len(rows) > _PAGE_SIZE else None,
    )
