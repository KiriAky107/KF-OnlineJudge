from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime

from kf_oj.contracts.judging import WireModel

NotificationCategory = Literal["comment", "reply", "like", "system", "message"]


class NotificationUnread(WireModel):
    comment: int = 0
    reply: int = 0
    like: int = 0
    system: int = 0
    message: int = 0
    total: int


class NotificationItem(WireModel):
    id: UUID
    category: NotificationCategory
    actor_name: str | None
    post_id: UUID | None
    title: str | None
    created_at: AwareDatetime
    read_at: AwareDatetime | None


class NotificationPage(WireModel):
    items: tuple[NotificationItem, ...]
    next_offset: int | None
