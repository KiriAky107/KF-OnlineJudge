from collections.abc import Awaitable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response

from kf_oj.api.dependencies import optional_principal, unsafe_principal
from kf_oj.contracts.community import (
    CreateDiscussion,
    CreateDiscussionComment,
    DiscussionComment,
    DiscussionCommentsPage,
    DiscussionDetail,
    DiscussionKind,
    DiscussionPage,
    DiscussionSort,
    DiscussionTag,
    DiscussionTagOptions,
    EditDiscussion,
    EditDiscussionComment,
    SetCommentLike,
    UploadedDiscussionImage,
)
from kf_oj.infra.raster import ANIMATED_MEDIA_TYPES
from kf_oj.modules.community.service import (
    CommunityConflict,
    CommunityPermissionDenied,
    CommunityRateLimited,
    CommunityService,
    InvalidDiscussionImage,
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
IMAGE_PATH = "/images/{digest}"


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
    except InvalidDiscussionImage as exc:
        raise HTTPException(422, str(exc)) from None


async def viewer_id(
    principal: Annotated[Principal | None, Depends(optional_principal)],
) -> UUID | None:
    return principal.account_id if principal else None


Viewer = Annotated[UUID | None, Depends(viewer_id)]


@router.get(
    "",
    response_model=DiscussionPage,
    responses={401: {"description": "Sign in to list your posts."}},
)
async def list_discussions(
    community: Community,
    viewer: Viewer,
    search: Annotated[str, Query(max_length=120, pattern=r"^[^\x00]*$")] = "",
    kind: DiscussionKind | None = None,
    problem_version_id: UUID | None = None,
    offset: Offset = 0,
    sort: DiscussionSort = "latest",
    tag: Annotated[DiscussionTag | None, Query()] = None,
    mine: bool = False,
):
    if mine and viewer is None:
        raise HTTPException(401, "authentication required")
    return await _action(
        community.page(
            search.strip(),
            kind,
            problem_version_id,
            offset,
            sort,
            viewer,
            tag,
            author_id=viewer if mine else None,
        )
    )


@router.post("", response_model=DiscussionDetail, status_code=201)
async def create_discussion(body: CreateDiscussion, principal: Writer, community: Community):
    return await _action(community.create_post(principal, body))


@router.get("/tags", response_model=DiscussionTagOptions)
async def discussion_tags(
    viewer: Viewer, community: Community, search: Annotated[DiscussionTag | None, Query()] = None
):
    return await _action(community.tags(search, viewer))


@router.post(
    "/images",
    status_code=201,
    responses={
        401: {"description": "Session required"},
        413: {"description": "Image exceeds 5 MiB"},
        415: {"description": "PNG, JPEG or WebP required"},
        422: {"description": "Invalid raster image"},
        429: {"description": "Image upload rate exceeded"},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                media: {"schema": {"type": "string", "format": "binary"}}
                for media in ANIMATED_MEDIA_TYPES
            },
        }
    },
)
async def upload_discussion_image(
    request: Request, principal: Writer, community: Community
) -> UploadedDiscussionImage:
    """Store a normalized WebP up to 5 MiB of input and return its read-only path."""
    media_type = request.headers.get("content-type", "").partition(";")[0]
    if media_type not in ANIMATED_MEDIA_TYPES:
        raise HTTPException(415, "invalid_discussion_image_type")
    digest = await _action(
        community.upload_discussion_image(principal, await request.body(), media_type)
    )
    return UploadedDiscussionImage(
        image_url=f"/api/v1/discussions{IMAGE_PATH.format(digest=digest)}"
    )


@router.get(
    IMAGE_PATH,
    response_class=Response,
    responses={
        200: {"content": {"image/webp": {"schema": {"type": "string", "format": "binary"}}}},
        404: {"description": "Discussion image unavailable"},
    },
)
async def get_discussion_image(
    digest: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")], viewer: Viewer, community: Community
) -> Response:
    data = await _action(community.discussion_image(digest, viewer))
    return Response(
        data,
        media_type="image/webp",
        headers={
            "Cache-Control": "private, max-age=86400, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{discussion_id}", response_model=DiscussionDetail)
async def get_discussion(
    discussion_id: UUID,
    community: Community,
    viewer: Annotated[Principal | None, Depends(optional_principal)],
):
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
    sort: DiscussionSort = "latest",
):
    return await _action(community.comments(discussion_id, offset, root_id, viewer, sort))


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
