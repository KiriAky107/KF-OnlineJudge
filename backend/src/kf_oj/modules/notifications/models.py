from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from kf_oj.infra.db.base import Base
from kf_oj.infra.db.columns import CreatedAt


class Notification(CreatedAt, Base):
    __tablename__ = "account_notifications"
    __table_args__ = (
        CheckConstraint(
            "category IN ('comment', 'reply', 'like', 'system', 'message')", name="category"
        ),
        Index("ix_account_notifications_page", "recipient_id", "category", "created_at", "id"),
        Index(
            "ix_account_notifications_unread",
            "recipient_id",
            "category",
            postgresql_where=text("read_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    recipient_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    category: Mapped[str] = mapped_column(String(7))
    actor_name: Mapped[str | None] = mapped_column(String(24))
    post_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("community_posts.id", ondelete="CASCADE")
    )
    title: Mapped[str | None] = mapped_column(String(120))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
