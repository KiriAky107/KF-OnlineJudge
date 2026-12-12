from typing import Annotated, Literal
from unicodedata import category, normalize
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, Field, StringConstraints, model_validator

from kf_oj.contracts.judging import WireModel

DiscussionKind = Literal["discussion", "solution"]
DiscussionSort = Literal["latest", "likes"]
DISCUSSION_IMAGE_BYTE_LIMIT = 5 * 1024 * 1024
DEFAULT_TAGS = ("chat", "help", "suggestion", "log", "solution")
_TAG_ALIASES = dict(zip(("闲聊", "求助", "建议", "记录", "题解"), DEFAULT_TAGS, strict=True))


def _normalize_tag(value: str) -> str:
    key = " ".join(normalize("NFKC", normalize("NFKC", value).casefold()).split())
    if not 1 <= len(key) <= 32 or any(category(char) in {"Cc", "Cf"} for char in key):
        raise ValueError("tag must contain 1 to 32 normalized characters")
    return _TAG_ALIASES.get(key, key)


DiscussionTag = Annotated[
    str,
    StringConstraints(min_length=1, max_length=80),
    AfterValidator(_normalize_tag),
    Field(description="Whitespace, Unicode and case are normalized to a global tag key"),
]
DiscussionTags = Annotated[
    tuple[DiscussionTag, ...],
    Field(max_length=8),
    AfterValidator(lambda tags: tuple(sorted(set(tags)))),
]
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
    problem_version_id: UUID | None = Field(
        default=None, description="Required for solutions; optional for discussions"
    )
    kind: DiscussionKind
    title: DiscussionTitle
    body: DiscussionText
    tags: DiscussionTags = ()

    @model_validator(mode="after")
    def require_solution_problem(self):
        if self.kind == "solution" and self.problem_version_id is None:
            raise ValueError("solutions require a published problem version")
        return self


class EditDiscussion(WireModel):
    revision: Revision
    title: DiscussionTitle
    body: DiscussionText
    tags: DiscussionTags | None = Field(default=None, description="Omit to keep current tags")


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
    problem_version_id: UUID | None
    problem_code: str | None
    problem_title: str | None
    author_id: UUID
    author_name: str
    author_nickname: str | None
    avatar_id: UUID | None = None
    kind: DiscussionKind
    title: str
    tags: tuple[str, ...]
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
    problem_counts: dict[DiscussionKind, int] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    items: tuple[DiscussionSummary, ...]
    next_offset: int | None


class DiscussionCommentsPage(WireModel):
    items: tuple[DiscussionComment, ...]
    next_offset: int | None


class DiscussionTagOptions(WireModel):
    defaults: tuple[str, ...] = DEFAULT_TAGS
    matches: tuple[str, ...]


class UploadedDiscussionImage(WireModel):
    image_url: str
