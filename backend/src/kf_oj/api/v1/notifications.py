from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from kf_oj.api.dependencies import current_principal, unsafe_principal
from kf_oj.api.v1.community import Community
from kf_oj.contracts.notifications import NotificationCategory, NotificationPage, NotificationUnread
from kf_oj.modules.identity.public import Principal
from kf_oj.modules.notifications.service import NotificationInbox

router = APIRouter(prefix="/notifications", tags=["notifications"])
Reader = Annotated[Principal, Depends(current_principal)]
Writer = Annotated[Principal, Depends(unsafe_principal)]


def inbox(request: Request) -> NotificationInbox:
    service = getattr(request.app.state, "notification_inbox", None)
    if service is None:
        raise HTTPException(503, "notification service unavailable")
    return service


Inbox = Annotated[NotificationInbox, Depends(inbox)]


@router.get("/unread")
async def get_unread_notifications(principal: Reader, service: Inbox) -> NotificationUnread:
    return await service.unread(principal.account_id)


@router.get("")
async def list_notifications(
    principal: Reader,
    service: Inbox,
    community: Community,
    category: NotificationCategory,
    offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
) -> NotificationPage:
    page = await service.page(principal.account_id, category, offset)
    post_ids = {item.post_id for item in page.items if item.post_id is not None}
    if not post_ids:
        return page
    titles = await community.notification_post_titles(principal.account_id, post_ids)
    items = []
    for item in page.items:
        if item.post_id is None:
            items.append(item)
        elif item.post_id in titles:
            items.append(item.model_copy(update={"title": titles[item.post_id]}))
        else:
            items.append(
                item.model_copy(update={"post_id": None, "actor_name": None, "title": None})
            )
    return NotificationPage(items=tuple(items), next_offset=page.next_offset)


@router.put("/read", status_code=204)
async def mark_notification_category_read(
    principal: Writer, service: Inbox, category: NotificationCategory
) -> Response:
    await service.mark_category_read(principal.account_id, category)
    return Response(status_code=204)


@router.put(
    "/{notification_id}/read",
    status_code=204,
    responses={404: {"description": "Notification not found"}},
)
async def mark_notification_read(
    principal: Writer, service: Inbox, notification_id: UUID
) -> Response:
    if not await service.mark_read(principal.account_id, notification_id):
        raise HTTPException(404, "notification unavailable")
    return Response(status_code=204)
