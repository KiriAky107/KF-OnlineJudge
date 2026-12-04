"""Discussion threads, comments, and append-only records of their previous text."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from kf_oj.infra.db.base import Base
from kf_oj.infra.db.columns import CreatedAt


class _Contribution(CreatedAt):
    id: Mapped[UUID] = mapped_column(primary_key=True)
    author_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    author_name: Mapped[str] = mapped_column(String(24))
    body: Mapped[str] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(server_default="1")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    hidden_by: Mapped[UUID | None] = mapped_column(ForeignKey("accounts.id"))
    hidden_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DiscussionPost(_Contribution, Base):
    __tablename__ = "community_posts"
    __table_args__ = (
        CheckConstraint("kind IN ('discussion', 'solution')", name="kind"),
        CheckConstraint(
            "kind <> 'solution' OR problem_version_id IS NOT NULL", name="solution_problem"
        ),
        CheckConstraint("char_length(title) BETWEEN 1 AND 120", name="title"),
        CheckConstraint("char_length(body) BETWEEN 1 AND 10000", name="body"),
        CheckConstraint("revision >= 1", name="revision"),
        CheckConstraint("(hidden_at IS NULL) = (hidden_by IS NULL)", name="moderation"),
        Index("ix_community_posts_page", "created_at", "id"),
        Index("ix_community_posts_problem", "problem_version_id", "created_at", "id"),
        Index("ix_community_posts_author", "author_id", "created_at"),
        Index("ix_community_posts_tags", "tags", postgresql_using="gin"),
    )

    problem_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("problem_versions.id"))
    kind: Mapped[str] = mapped_column(String(10))
    title: Mapped[str] = mapped_column(String(120))
    tags: Mapped[list[str]] = mapped_column(ARRAY(String(32)))


class DiscussionReply(_Contribution, Base):
    __tablename__ = "community_comments"
    __table_args__ = (
        CheckConstraint("char_length(body) BETWEEN 1 AND 2000", name="body"),
        CheckConstraint("revision >= 1", name="revision"),
        CheckConstraint("(hidden_at IS NULL) = (hidden_by IS NULL)", name="moderation"),
        Index("ix_community_comments_post", "post_id", "created_at", "id"),
        Index("ix_community_comments_author", "author_id", "created_at"),
        Index("ix_community_comments_floor", "post_id", "root_id", "created_at", "id"),
    )

    post_id: Mapped[UUID] = mapped_column(ForeignKey("community_posts.id"))
    root_id: Mapped[UUID | None] = mapped_column(ForeignKey("community_comments.id"))
    reply_to_id: Mapped[UUID | None] = mapped_column(ForeignKey("community_comments.id"))


class CommentLike(Base):
    __tablename__ = "community_comment_likes"

    comment_id: Mapped[UUID] = mapped_column(ForeignKey("community_comments.id"), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"), primary_key=True)


class _PreviousText:
    revision: Mapped[int] = mapped_column(primary_key=True)
    body: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PreviousPost(_PreviousText, Base):
    __tablename__ = "community_post_revisions"

    entry_id: Mapped[UUID] = mapped_column(ForeignKey("community_posts.id"), primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    tags: Mapped[list[str]] = mapped_column(ARRAY(String(32)))


class PreviousReply(_PreviousText, Base):
    __tablename__ = "community_comment_revisions"

    entry_id: Mapped[UUID] = mapped_column(ForeignKey("community_comments.id"), primary_key=True)


class Notice(CreatedAt, Base):
    __tablename__ = "site_notices"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(32))
    body: Mapped[str] = mapped_column(String(4000))
    visible: Mapped[bool]


class Slide(Base):
    __tablename__ = "site_carousel"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(80))
    subtitle: Mapped[str] = mapped_column(String(60), server_default="")
    image_url: Mapped[str] = mapped_column(String(2048))
    position: Mapped[int]
    visible: Mapped[bool]


class CarouselImage(Base):
    __tablename__ = "site_carousel_images"

    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    data: Mapped[bytes]


class DiscussionImage(CreatedAt, Base):
    __tablename__ = "community_images"
    __table_args__ = (Index("ix_community_images_author", "author_id", "created_at"),)

    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    author_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    data: Mapped[bytes]
