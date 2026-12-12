"""Publishing, editing and moderating site-wide community contributions."""

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from hashlib import sha256
from uuid import UUID, uuid5

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kf_oj.contracts.community import (
    CreateDiscussion,
    CreateDiscussionComment,
    DiscussionComment,
    DiscussionCommentsPage,
    DiscussionDetail,
    DiscussionKind,
    DiscussionPage,
    DiscussionSort,
    DiscussionTagOptions,
    EditDiscussion,
    EditDiscussionComment,
)
from kf_oj.contracts.site import (
    AdminNotice,
    AdminNoticePage,
    AdminSlide,
    CarouselSlide,
    SaveNotice,
    SaveSlide,
    SiteNotice,
)
from kf_oj.infra.raster import normalize_raster
from kf_oj.infra.redis import RedisServices
from kf_oj.modules.contests.public import has_active_participation
from kf_oj.modules.identity.public import AdministrationPort, Principal
from kf_oj.modules.notifications.public import record_discussion_notification
from kf_oj.modules.problems.public import public_version_titles, published_by

from .models import (
    CarouselImage,
    CommentLike,
    DiscussionImage,
    Notice,
    PreviousPost,
    PreviousReply,
    Slide,
)
from .models import DiscussionPost as Post
from .models import DiscussionReply as Reply
from .queries import (
    ResourceUnavailable,
    comment_detail,
    comments_page,
    post_detail,
    posts_page,
    tag_options,
    visible_post_titles,
)


class CommunityConflict(ValueError):
    pass


class CommunityPermissionDenied(ValueError):
    pass


class CommunityRateLimited(ValueError):
    pass


class InvalidDiscussionImage(ValueError):
    pass


async def _lock_author(db: AsyncSession, account_id: UUID) -> None:
    # Serialize admission across all sessions of the author, including creation-key retries.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(1262907473, :key)"),
        {"key": int.from_bytes(account_id.bytes[-4:], "big", signed=True)},
    )


async def _check_rate(db, entity, author_id: UUID, limit: int, error: str):
    count = await db.scalar(
        select(func.count())
        .select_from(entity)
        .where(
            entity.author_id == author_id,
            entity.created_at >= func.clock_timestamp() - timedelta(minutes=1),
        )
    )
    if count >= limit:
        raise CommunityRateLimited(error)


async def _visible_version(db, version_id: UUID | None, error: str) -> None:
    if (
        version_id is not None
        and await db.scalar(public_version_titles(version_id=version_id, lock=True)) is None
    ):
        raise ResourceUnavailable(error)


async def _post(db, post_id, *, write=False, allow_hidden=False):
    row = await db.scalar(select(Post).where(Post.id == post_id).with_for_update(read=not write))
    if row is None or (row.hidden_at is not None and not allow_hidden):
        raise ResourceUnavailable("discussion_unavailable")
    await _visible_version(db, row.problem_version_id, "discussion_unavailable")
    return row


async def _reply(db, post_id, comment_id, *, allow_hidden=False):
    row = await db.scalar(
        select(Reply).where(Reply.post_id == post_id, Reply.id == comment_id).with_for_update()
    )
    if row is None or (row.hidden_at is not None and not allow_hidden):
        raise ResourceUnavailable("comment_unavailable")
    return row


async def _initial(db, row, history):
    if row.revision == 1:
        return row
    return (
        await db.scalars(select(history).where(history.entry_id == row.id, history.revision == 1))
    ).one()


def _needs_edit(current: int, requested: int, unchanged: bool, error: str) -> bool:
    # A client may have lost the successful response for exactly this edit.
    if unchanged and requested in (current, current - 1):
        return False
    if requested != current:
        raise CommunityConflict(error)
    return True


class CommunityService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        identity: AdministrationPort,
        redis: RedisServices,
    ):
        self.redis = redis
        self._image_slots = asyncio.Semaphore(2)
        self.sessions = sessions
        self.identity = identity

    async def carousel(self) -> tuple[CarouselSlide, ...]:
        query = select(Slide).where(Slide.visible).order_by(Slide.position, Slide.id)
        async with self.sessions() as db:
            return tuple(
                CarouselSlide.model_validate(row, from_attributes=True)
                for row in await db.scalars(query)
            )

    async def admin_carousel(self, principal: Principal) -> tuple[AdminSlide, ...]:
        async with self.sessions.begin() as db:
            await self.identity.require_super_admin(db, principal)
            rows = await db.scalars(select(Slide).order_by(Slide.position, Slide.id))
            return tuple(AdminSlide.model_validate(row, from_attributes=True) for row in rows)

    async def save_slide(self, principal: Principal, slide_id: UUID, content: SaveSlide) -> None:
        values = content.model_dump()
        async with self.sessions.begin() as db:
            await self.identity.require_super_admin(db, principal)
            await db.execute(
                insert(Slide)
                .values(id=slide_id, **values)
                .on_conflict_do_update(index_elements=[Slide.id], set_=values)
            )

    async def upload_carousel_image(
        self, principal: Principal, content: bytes, media_type: str
    ) -> str:
        data = await asyncio.to_thread(normalize_raster, content, media_type, (1920, 1920))
        digest = sha256(data).hexdigest()
        async with self.sessions.begin() as db:
            await self.identity.require_super_admin(db, principal)
            await db.execute(
                insert(CarouselImage).values(digest=digest, data=data).on_conflict_do_nothing()
            )
        return digest

    async def carousel_image(self, digest: str) -> bytes | None:
        async with self.sessions() as db:
            return await db.scalar(select(CarouselImage.data).where(CarouselImage.digest == digest))

    async def notices(self, limit: int) -> tuple[SiteNotice, ...]:
        query = (
            select(Notice)
            .where(Notice.visible)
            .order_by(Notice.created_at.desc(), Notice.id.desc())
            .limit(limit)
        )
        async with self.sessions() as db:
            return tuple(
                SiteNotice.model_validate(row, from_attributes=True)
                for row in await db.scalars(query)
            )

    async def admin_notices(self, principal: Principal, offset: int, limit: int) -> AdminNoticePage:
        async with self.sessions.begin() as db:
            await self.identity.require_super_admin(db, principal)
            rows = (
                await db.scalars(
                    select(Notice)
                    .order_by(Notice.created_at.desc(), Notice.id.desc())
                    .offset(offset)
                    .limit(limit + 1)
                )
            ).all()
            return AdminNoticePage(
                items=tuple(
                    AdminNotice.model_validate(row, from_attributes=True) for row in rows[:limit]
                ),
                next_offset=offset + limit if len(rows) > limit else None,
            )

    async def save_notice(self, principal: Principal, notice_id: UUID, content: SaveNotice) -> None:
        values = content.model_dump()
        async with self.sessions.begin() as db:
            await self.identity.require_super_admin(db, principal)
            await db.execute(
                insert(Notice)
                .values(id=notice_id, **values)
                .on_conflict_do_update(index_elements=[Notice.id], set_=values)
            )

    @asynccontextmanager
    async def _discussion_session(self, account_id: UUID | None):
        async with self.sessions.begin() as db:
            if account_id is not None and await has_active_participation(
                db, account_id, discussion=True
            ):
                raise CommunityPermissionDenied("discussions unavailable during contest")
            yield db

    async def page(
        self,
        search: str,
        kind: DiscussionKind | None,
        problem_version_id: UUID | None,
        offset: int,
        sort: DiscussionSort,
        viewer_id: UUID | None,
        tag: str | None = None,
        *,
        author_id: UUID | None = None,
    ) -> DiscussionPage:
        async with self._discussion_session(viewer_id) as db:
            return await posts_page(
                db, search, kind, problem_version_id, offset, sort, tag, author_id=author_id
            )

    async def tags(self, search: str | None, viewer_id: UUID | None) -> DiscussionTagOptions:
        async with self._discussion_session(viewer_id) as db:
            return await tag_options(db, search)

    async def upload_discussion_image(
        self, principal: Principal, content: bytes, media_type: str
    ) -> str:
        async with self._discussion_session(principal.account_id) as db:
            await self._require_posting(db, principal)
        if (
            await self.redis.retry_after(
                "discussion-image", str(principal.account_id), limit=5, seconds=60
            )
            or self._image_slots.locked()
        ):
            raise CommunityRateLimited("discussion_image_rate_limited")
        # A cancelled request cannot stop a running decoder. Return the slot only
        # when the actual conversion finishes, even if its caller has gone away.
        await self._image_slots.acquire()
        conversion = asyncio.create_task(
            asyncio.to_thread(
                normalize_raster, content, media_type, (1920, 1920), allow_animated=True
            )
        )
        conversion.add_done_callback(lambda _: self._image_slots.release())
        try:
            data = await asyncio.shield(conversion)
        except ValueError as exc:
            raise InvalidDiscussionImage("invalid_discussion_image") from exc
        digest = sha256(data).hexdigest()
        async with self._discussion_session(principal.account_id) as db:
            await self._require_posting(db, principal)
            await db.execute(
                insert(DiscussionImage)
                .values(digest=digest, author_id=principal.account_id, data=data)
                .on_conflict_do_nothing()
            )
            return digest

    async def discussion_image(self, digest: str, viewer_id: UUID | None) -> bytes:
        async with self._discussion_session(viewer_id) as db:
            data = await db.scalar(
                select(DiscussionImage.data).where(DiscussionImage.digest == digest)
            )
            if data is None:
                raise ResourceUnavailable("discussion_image_unavailable")
            return data

    async def detail(self, post_id: UUID, viewer: Principal | None) -> DiscussionDetail:
        async with self._discussion_session(viewer.account_id if viewer else None) as db:
            post = await post_detail(db, post_id)
            if viewer:
                post = post.model_copy(
                    update={
                        "can_moderate": await self._can_moderate(
                            db, viewer, post.problem_version_id
                        )
                    }
                )
            return post

    async def notification_post_titles(
        self, viewer_id: UUID, post_ids: set[UUID]
    ) -> dict[UUID, str]:
        try:
            async with self._discussion_session(viewer_id) as db:
                return await visible_post_titles(db, post_ids)
        except CommunityPermissionDenied:
            return {}

    async def comments(
        self,
        post_id: UUID,
        offset: int,
        root_id: UUID | None,
        viewer_id: UUID | None,
        sort: DiscussionSort = "latest",
    ) -> DiscussionCommentsPage:
        async with self._discussion_session(viewer_id) as db:
            return await comments_page(db, post_id, offset, root_id, viewer_id, sort)

    async def _require_posting(self, db, principal):
        if await self.identity.posting_muted(db, principal):
            raise CommunityPermissionDenied("account muted")

    async def _can_moderate(self, db, principal, version_id):
        return principal.is_administrator or (
            version_id is not None
            and principal.role == "problem_admin"
            and await published_by(db, version_id, principal.account_id)
        )

    async def _require_moderator(self, db, principal, version_id):
        await self.identity.require_active_session(db, principal)
        if not await self._can_moderate(db, principal, version_id):
            raise CommunityPermissionDenied("community_moderation_forbidden")

    async def create_post(self, principal: Principal, body: CreateDiscussion) -> DiscussionDetail:
        author = principal.account_id
        post_id = uuid5(author, f"community-post:{body.idempotency_key}")
        tags = list(body.tags or ("solution" if body.kind == "solution" else "chat",))
        async with self._discussion_session(principal.account_id) as db:
            await self._require_posting(db, principal)
            await _lock_author(db, author)
            post = await db.scalar(
                select(Post).where(Post.id == post_id).with_for_update(read=True)
            )
            if post is None:
                await _visible_version(db, body.problem_version_id, "problem_version_unavailable")
                await _check_rate(db, Post, author, 5, "discussion_rate_limited")
                db.add(
                    Post(
                        id=post_id,
                        author_id=author,
                        author_name=principal.username,
                        problem_version_id=body.problem_version_id,
                        kind=body.kind,
                        title=body.title,
                        body=body.body,
                        tags=tags,
                    )
                )
                await db.flush()
            else:
                if post.hidden_at is not None:
                    raise ResourceUnavailable("discussion_unavailable")
                await _visible_version(db, post.problem_version_id, "discussion_unavailable")
                original = await _initial(db, post, PreviousPost)
                if (
                    post.author_id,
                    post.problem_version_id,
                    post.kind,
                    original.title,
                    original.body,
                    original.tags,
                ) != (author, body.problem_version_id, body.kind, body.title, body.body, tags):
                    raise CommunityConflict("discussion_key_reused")
            return await post_detail(db, post_id)

    async def edit_post(
        self, principal: Principal, post_id: UUID, body: EditDiscussion
    ) -> DiscussionDetail:
        async with self._discussion_session(principal.account_id) as db:
            await self._require_posting(db, principal)
            post = await _post(db, post_id, write=True)
            if post.author_id != principal.account_id:
                raise CommunityPermissionDenied("discussion_edit_forbidden")
            tags = post.tags if body.tags is None else list(body.tags)
            unchanged = (post.title, post.body, post.tags) == (body.title, body.body, tags)
            if _needs_edit(post.revision, body.revision, unchanged, "discussion_revision_conflict"):
                edited_at = await db.scalar(select(func.clock_timestamp()))
                db.add(
                    PreviousPost(
                        entry_id=post.id,
                        revision=post.revision,
                        title=post.title,
                        body=post.body,
                        tags=post.tags,
                        updated_at=post.updated_at,
                    )
                )
                post.revision += 1
                post.title, post.body = body.title, body.body
                post.tags = tags
                post.updated_at = edited_at
                await db.flush()
            return await post_detail(db, post_id)

    async def create_comment(
        self, principal: Principal, post_id: UUID, body: CreateDiscussionComment
    ) -> DiscussionComment:
        author = principal.account_id
        comment_id = uuid5(author, f"community-comment:{body.idempotency_key}")
        async with self._discussion_session(principal.account_id) as db:
            await self._require_posting(db, principal)
            await _lock_author(db, author)
            post = await _post(db, post_id)
            reply = await db.scalar(
                select(Reply).where(Reply.id == comment_id).with_for_update(read=True)
            )
            if reply is None:
                await _check_rate(db, Reply, author, 20, "comment_rate_limited")
                target = await _reply(db, post_id, body.reply_to_id) if body.reply_to_id else None
                reply = Reply(
                    root_id=(target.root_id or target.id) if target else None,
                    reply_to_id=body.reply_to_id,
                    id=comment_id,
                    author_id=author,
                    author_name=principal.username,
                    post_id=post_id,
                    body=body.body,
                )
                db.add(reply)
                record_discussion_notification(
                    db,
                    "reply" if target else "comment",
                    recipient_id=target.author_id if target else post.author_id,
                    actor_id=author,
                    actor_name=principal.username,
                    post_id=post.id,
                )
                await db.flush()
            else:
                if reply.hidden_at is not None:
                    raise ResourceUnavailable("comment_unavailable")
                original = await _initial(db, reply, PreviousReply)
                if (reply.author_id, reply.post_id, reply.reply_to_id, original.body) != (
                    author,
                    post_id,
                    body.reply_to_id,
                    body.body,
                ):
                    raise CommunityConflict("comment_key_reused")
            return await comment_detail(db, reply.id, principal.account_id)

    async def edit_comment(
        self, principal: Principal, post_id: UUID, comment_id: UUID, body: EditDiscussionComment
    ) -> DiscussionComment:
        async with self._discussion_session(principal.account_id) as db:
            await self._require_posting(db, principal)
            await _post(db, post_id)
            reply = await _reply(db, post_id, comment_id)
            if reply.author_id != principal.account_id:
                raise CommunityPermissionDenied("comment_edit_forbidden")
            if _needs_edit(
                reply.revision, body.revision, reply.body == body.body, "comment_revision_conflict"
            ):
                edited_at = await db.scalar(select(func.clock_timestamp()))
                db.add(
                    PreviousReply(
                        entry_id=reply.id,
                        revision=reply.revision,
                        body=reply.body,
                        updated_at=reply.updated_at,
                    )
                )
                reply.revision += 1
                reply.body = body.body
                reply.updated_at = edited_at
                await db.flush()
            return await comment_detail(db, reply.id, principal.account_id)

    async def set_like(
        self, principal: Principal, post_id: UUID, comment_id: UUID, liked: bool
    ) -> DiscussionComment:
        async with self._discussion_session(principal.account_id) as db:
            await self._require_posting(db, principal)
            await _post(db, post_id)
            reply = await _reply(db, post_id, comment_id)
            if liked:
                added = await db.scalar(
                    insert(CommentLike)
                    .values(comment_id=comment_id, account_id=principal.account_id)
                    .on_conflict_do_nothing()
                    .returning(CommentLike.comment_id)
                )
                if added is not None:
                    record_discussion_notification(
                        db,
                        "like",
                        recipient_id=reply.author_id,
                        actor_id=principal.account_id,
                        actor_name=principal.username,
                        post_id=post_id,
                    )
            else:
                await db.execute(
                    delete(CommentLike).where(
                        CommentLike.comment_id == comment_id,
                        CommentLike.account_id == principal.account_id,
                    )
                )
            return await comment_detail(db, comment_id, principal.account_id)

    async def hide_post(self, principal: Principal, post_id: UUID) -> None:
        async with self._discussion_session(principal.account_id) as db:
            post = await _post(db, post_id, write=True, allow_hidden=True)
            await self._require_moderator(db, principal, post.problem_version_id)
            if post.hidden_at is None:
                post.hidden_at = await db.scalar(select(func.clock_timestamp()))
                post.hidden_by = principal.account_id

    async def hide_comment(self, principal: Principal, post_id: UUID, comment_id: UUID) -> None:
        async with self._discussion_session(principal.account_id) as db:
            post = await _post(db, post_id, write=True)
            await self._require_moderator(db, principal, post.problem_version_id)
            reply = await _reply(db, post_id, comment_id, allow_hidden=True)
            if reply.hidden_at is None:
                reply.hidden_at = await db.scalar(select(func.clock_timestamp()))
                reply.hidden_by = principal.account_id
                if reply.root_id is None:
                    await db.execute(
                        update(Reply)
                        .where(
                            Reply.post_id == post_id,
                            Reply.root_id == reply.id,
                            Reply.hidden_at.is_(None),
                        )
                        .values(hidden_at=reply.hidden_at, hidden_by=principal.account_id)
                    )
