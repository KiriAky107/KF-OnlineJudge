from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from kf_oj.contracts.notifications import NotificationCategory

from .models import Notification


def record_discussion_notification(
    db: AsyncSession,
    category: NotificationCategory,
    *,
    recipient_id: UUID,
    actor_id: UUID,
    actor_name: str,
    post_id: UUID,
) -> None:
    """Enqueue an inbox item in the transaction that owns the community action."""
    if recipient_id != actor_id:
        db.add(
            Notification(
                id=uuid4(),
                recipient_id=recipient_id,
                category=category,
                actor_name=actor_name,
                post_id=post_id,
            )
        )
