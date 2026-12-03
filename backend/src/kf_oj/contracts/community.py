from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints

from kf_oj.contracts.judging import WireModel

DiscussionKind = Literal["discussion", "solution"]
DiscussionSort = Literal["latest", "likes"]
DiscussionTitle = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\x00]*$"),
]
NONBLANK_TEXT = r"^[^\x00]*[^\s\x00][^\x00]*$"
DiscussionText = Annotated[
    str, StringConstraints(min_length=1, max_length=10000, pattern=NONBLANK_TEXT)
]
CommentText = Annotated[
    str, StringConstraints(min_length=1, max_length=2000, pattern=NONBLANK_TEXT)
]
Revision = Annotated[int, Field(strict=True, ge=1)]


class CreateDiscussion(WireModel):
    idempotency_key: UUID
    problem_version_id: UUID
    kind: DiscussionKind
    title: DiscussionTitle
    body: DiscussionText


class EditDiscussion(WireModel):
    revision: Revision
    title: DiscussionTitle
    body: DiscussionText


class CreateDiscussionComment(WireModel):
    idempotency_key: UUID
    body: CommentText
    reply_to_id: UUID | None = None


class SetCommentLike(WireModel):
    liked: bool


class EditDiscussionComment(WireModel):
    revision: Revision
    body: CommentText


class DiscussionSummary(WireModel):
    id: UUID
    problem_version_id: UUID
    problem_code: str
    problem_title: str
    author_id: UUID
    author_name: str
    author_nickname: str | None
    avatar_id: UUID | None = None
    kind: DiscussionKind
    title: str
    created_at: AwareDatetime
    updated_at: AwareDatetime
    revision: Revision
    comment_count: Annotated[int, Field(ge=0)]
    like_count: Annotated[
        int, Field(ge=0, description="Total likes on visible comments and replies")
    ]


class DiscussionDetail(DiscussionSummary):
    can_moderate: bool = False
    body: str


class DiscussionComment(WireModel):
    id: UUID
    author_id: UUID
    author_name: str
    author_nickname: str | None
    avatar_id: UUID | None = None
    body: str
    created_at: AwareDatetime
    updated_at: AwareDatetime
    revision: Revision
    reply_to_name: str | None
    reply_to_nickname: str | None
    reply_count: Annotated[int, Field(ge=0)]
    like_count: Annotated[int, Field(ge=0)]
    liked: bool


class DiscussionPage(WireModel):
    items: tuple[DiscussionSummary, ...]
    next_offset: int | None


class DiscussionCommentsPage(WireModel):
    items: tuple[DiscussionComment, ...]
    next_offset: int | None
