from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, Field, HttpUrl, StringConstraints

from kf_oj.contracts.judging import WireModel

CAROUSEL_IMAGE_BYTE_LIMIT = 5 * 1024 * 1024
SITE_IMAGE_BYTE_LIMIT = 512 * 1024
SiteImageKind = Literal["logo", "favicon"]
SiteImageDigest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
SiteLocale = Literal["zh-CN", "en-US"]


def public_link(value: HttpUrl) -> HttpUrl:
    if value.username is not None or value.password is not None:
        raise ValueError("filing link cannot contain credentials")
    return value


class SiteSettings(WireModel):
    site_name: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$"
        ),
    ]
    site_subtitle: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=120, pattern=r"^[^\x00-\x1f\x7f]*$"),
    ] = ""
    footer_copyright: (
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True, max_length=160, pattern=r"^[^\x00-\x1f\x7f]*$"
            ),
        ]
        | None
    ) = None
    icp_number: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=64, pattern=r"^[^\x00-\x1f\x7f]*$")
    ] = ""
    police_filing_number: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=64, pattern=r"^[^\x00-\x1f\x7f]*$")
    ] = ""
    police_filing_url: Annotated[HttpUrl, AfterValidator(public_link)] | None = None
    footer_note: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=320, pattern=r"^[^\x00]*$")
    ] = ""
    default_locale: SiteLocale = "zh-CN"
    public_registration_enabled: bool


class SiteBranding(SiteSettings):
    logo_url: str | None
    favicon_url: str | None


RankingOrder = Literal["acm", "oi", "cf", "solved", "rating"]


class RankingEntry(WireModel):
    rank: int
    username: str
    nickname: str | None
    avatar_id: UUID | None = None
    signature: str | None = None
    solved: int
    submissions: int
    acceptance_rate: float
    oi_score: int | float | None = None
    rating: int | None


class RankingPage(WireModel):
    items: tuple[RankingEntry, ...]
    next_offset: int | None


class AdminOverview(WireModel):
    users: int
    public_problems: int
    today_submissions: int
    today_accepted: int


class PracticeDay(WireModel):
    day: date
    total: int
    accepted: int


class NoticeContent(WireModel):
    title: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\x00]*$"
        ),
    ]
    category: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=32, pattern=r"^[^\x00]*$"
        ),
    ]
    body: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=4000, pattern=r"^[^\x00]*$"
        ),
    ]


class SaveNotice(NoticeContent):
    visible: bool


class SiteNotice(NoticeContent):
    id: UUID
    created_at: AwareDatetime


class AdminNotice(SiteNotice):
    visible: bool


class AdminNoticePage(WireModel):
    items: tuple[AdminNotice, ...]
    next_offset: int | None


class SlideContent(WireModel):
    title: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00]*$"
        ),
    ]
    subtitle: Annotated[str, StringConstraints(max_length=60, pattern=r"^[^\x00]*$")] = ""
    image_url: Annotated[
        str,
        StringConstraints(max_length=2048, pattern=r"^(https://[^/\s\\]+|/[^/\s\\])[^\s\\\x00]*$"),
    ]


class CarouselSlide(SlideContent):
    id: UUID


class SaveSlide(SlideContent):
    position: Annotated[int, Field(ge=0, le=2147483647)]
    visible: bool


class AdminSlide(SaveSlide):
    id: UUID


class UploadedCarouselImage(WireModel):
    image_url: str
