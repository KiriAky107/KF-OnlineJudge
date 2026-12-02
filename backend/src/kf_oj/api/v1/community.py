from collections.abc import Awaitable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from kf_oj.api.dependencies import SESSION_COOKIE, identity_service, unsafe_principal
from kf_oj.contracts.community import (
    CreateDiscussion,
    CreateDiscussionComment,
    DiscussionComment,
    DiscussionCommentsPage,
    DiscussionDetail,
    DiscussionKind,
    DiscussionPage,
    DiscussionSort,
    EditDiscussion,
    EditDiscussionComment,
    SetCommentLike,
)
from kf_oj.modules.community.service import (
    CommunityConflict,
    CommunityPermissionDenied,
    CommunityRateLimited,
    CommunityService,
    ResourceUnavailable,
)
from kf_oj.modules.identity.public import AuthenticationFailed, Principal

router = APIRouter(
    prefix="/discussions",
    tags=["community"],
    responses={
        403: {
            "description": "Forbidden. Confirmed participants receive "
            "'discussions unavailable during contest' until the contest ends."
        }
    },
)
Writer = Annotated[Principal, Depends(unsafe_principal)]
Offset = Annotated[int, Query(ge=0, le=2147483647)]


def service(request: Request) -> CommunityService:
    community = getattr(request.app.state, "community", None)
    if community is None:
        raise HTTPException(503, "community_service_unavailable")
    return community


Community = Annotated[CommunityService, Depends(service)]


async def _action[Result](operation: Awaitable[Result]) -> Result:
    try:
        return await operation
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None
    except CommunityPermissionDenied as exc:
        raise HTTPException(403, str(exc)) from None
    except ResourceUnavailable as exc:
        raise HTTPException(404, str(exc)) from None
    except CommunityRateLimited as exc:
        raise HTTPException(429, str(exc)) from None
    except CommunityConflict as exc:
        raise HTTPException(409, str(exc)) from None


async def viewer_id(request: Request) -> UUID | None:
    if token := request.cookies.get(SESSION_COOKIE):
        try:
            return (await identity_service(request).authenticate(token)).account_id
        except AuthenticationFailed:
            pass  # Expired sessions retain public read access.
    return None


Viewer = Annotated[UUID | None, Depends(viewer_id)]


@router.get("", response_model=DiscussionPage)
async def list_discussions(
    community: Community,
    viewer: Viewer,
    search: Annotated[str, Query(max_length=120, pattern=r"^[^\x00]*$")] = "",
    kind: DiscussionKind | None = None,
    problem_version_id: UUID | None = None,
    offset: Offset = 0,
    sort: DiscussionSort = "latest",
):
    return await _action(
        community.page(search.strip(), kind, problem_version_id, offset, sort, viewer)
    )


@router.post("", response_model=DiscussionDetail, status_code=201)
async def create_discussion(body: CreateDiscussion, principal: Writer, community: Community):
    return await _action(community.create_post(principal, body))


@router.get("/{discussion_id}", response_model=DiscussionDetail)
async def get_discussion(discussion_id: UUID, community: Community, viewer: Viewer):
    return await _action(community.detail(discussion_id, viewer))


@router.put("/{discussion_id}", response_model=DiscussionDetail)
async def edit_discussion(
    discussion_id: UUID, body: EditDiscussion, principal: Writer, community: Community
):
    return await _action(community.edit_post(principal, discussion_id, body))


@router.delete("/{discussion_id}", status_code=204)
async def hide_discussion(discussion_id: UUID, principal: Writer, community: Community) -> None:
    await _action(community.hide_post(principal, discussion_id))


@router.get("/{discussion_id}/comments", response_model=DiscussionCommentsPage)
async def list_discussion_comments(
    discussion_id: UUID,
    viewer: Viewer,
    community: Community,
    offset: Offset = 0,
    root_id: UUID | None = None,
):
    return await _action(community.comments(discussion_id, offset, root_id, viewer))


@router.post("/{discussion_id}/comments", response_model=DiscussionComment, status_code=201)
async def create_discussion_comment(
    discussion_id: UUID, body: CreateDiscussionComment, principal: Writer, community: Community
):
    return await _action(community.create_comment(principal, discussion_id, body))


@router.put("/{discussion_id}/comments/{comment_id}", response_model=DiscussionComment)
async def edit_discussion_comment(
    discussion_id: UUID,
    comment_id: UUID,
    body: EditDiscussionComment,
    principal: Writer,
    community: Community,
):
    return await _action(community.edit_comment(principal, discussion_id, comment_id, body))


@router.delete("/{discussion_id}/comments/{comment_id}", status_code=204)
async def hide_discussion_comment(
    discussion_id: UUID, comment_id: UUID, principal: Writer, community: Community
) -> None:
    await _action(community.hide_comment(principal, discussion_id, comment_id))


@router.put("/{discussion_id}/comments/{comment_id}/like", response_model=DiscussionComment)
async def set_discussion_comment_like(
    discussion_id: UUID,
    comment_id: UUID,
    body: SetCommentLike,
    principal: Writer,
    community: Community,
):
    return await _action(community.set_like(principal, discussion_id, comment_id, body.liked))
