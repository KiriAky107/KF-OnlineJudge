from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kf_oj.contracts.notifications import (
    NotificationCategory,
    NotificationItem,
    NotificationPage,
    NotificationUnread,
)

from .models import Notification

PAGE_SIZE = 20


class NotificationInbox:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    async def unread(self, recipient_id: UUID) -> NotificationUnread:
        query = (
            select(Notification.category, func.count())
            .where(Notification.recipient_id == recipient_id, Notification.read_at.is_(None))
            .group_by(Notification.category)
        )
        async with self.sessions() as db:
            counts = {category: count for category, count in await db.execute(query)}
        return NotificationUnread(total=sum(counts.values()), **counts)

    async def page(
        self, recipient_id: UUID, category: NotificationCategory, offset: int
    ) -> NotificationPage:
        query = (
            select(Notification)
            .where(Notification.recipient_id == recipient_id, Notification.category == category)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .offset(offset)
            .limit(PAGE_SIZE + 1)
        )
        async with self.sessions() as db:
            rows = (await db.scalars(query)).all()
        return NotificationPage(
            items=tuple(
                NotificationItem.model_validate(row, from_attributes=True)
                for row in rows[:PAGE_SIZE]
            ),
            next_offset=offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None,
        )

    async def mark_read(self, recipient_id: UUID, notification_id: UUID) -> bool:
        async with self.sessions.begin() as db:
            return (
                await db.scalar(
                    update(Notification)
                    .where(
                        Notification.recipient_id == recipient_id,
                        Notification.id == notification_id,
                    )
                    .values(read_at=func.coalesce(Notification.read_at, func.now()))
                    .returning(Notification.id)
                )
            ) is not None

    async def mark_category_read(self, recipient_id: UUID, category: NotificationCategory) -> None:
        async with self.sessions.begin() as db:
            await db.execute(
                update(Notification)
                .where(
                    Notification.recipient_id == recipient_id,
                    Notification.category == category,
                    Notification.read_at.is_(None),
                )
                .values(read_at=func.now())
            )
