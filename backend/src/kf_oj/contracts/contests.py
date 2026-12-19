from ipaddress import ip_network
from json import dumps
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)

from kf_oj.contracts.identity import PublicProfile
from kf_oj.contracts.judge_nodes import Label
from kf_oj.contracts.judging import Verdict, WireModel
from kf_oj.contracts.submissions import PublicCaseResult, SubmissionSummary

RATED_CAPACITY = 512
ContestKey = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")]
ContestFormat = Literal["acm", "oi"]
ParticipationMode = Literal["individual", "team"]
RegistrationMode = Literal["open", "password", "contest_accounts_only"]
ContestPassword = Annotated[SecretStr, Field(min_length=1, max_length=128)]


def _disable_contest_agent(_legacy_setting: bool) -> bool:
    # Keep accepting the field from older clients and stored schedules.
    return True


ContestAgentDisabled = Annotated[bool, AfterValidator(_disable_contest_agent)]


class Standing(WireModel):
    username: Annotated[str, Field(pattern=r"^[a-z0-9_]{3,24}$")]
    rank: Annotated[int, Field(ge=1, le=RATED_CAPACITY)]


class SettleContest(WireModel):
    key: ContestKey
    title: Annotated[str, Field(min_length=1, max_length=120)]
    ended_at: AwareDatetime
    standings: (
        Annotated[tuple[Standing, ...], Field(min_length=2, max_length=RATED_CAPACITY)] | None
    ) = None

    @model_validator(mode="after")
    def valid_standings(self):
        if not self.title.strip():
            raise ValueError("contest requires a title")
        if self.standings is None:
            return self
        if len({row.username for row in self.standings}) != len(self.standings):
            raise ValueError("contest requires a title and distinct entrants")
        ordered = sorted(row.rank for row in self.standings)
        for place, rank in enumerate(ordered, 1):
            if (place == 1 or rank != ordered[place - 2]) and rank != place:
                raise ValueError("use competition ranks, for example 1, 2, 2, 4")
        return self


class ContestSettlement(WireModel):
    key: str
    title: str
    ended_at: AwareDatetime
    settled_at: AwareDatetime
    participants: int
    teams: int = 0


class RatingEntry(WireModel):
    name: str
    rank: int
    old_rating: int
    new_rating: int


class ContestRatingSummary(WireModel):
    settlement: ContestSettlement
    individuals: tuple[RatingEntry, ...]
    teams: tuple[RatingEntry, ...]


class RatingChange(WireModel):
    scheduled: bool = True
    contest_key: str
    title: str
    ended_at: AwareDatetime
    rank: int
    old_rating: int
    new_rating: int


class ContestRating(WireModel):
    rating: int | None
    highest_rating: int | None
    rated_contests: int
    history: tuple[RatingChange, ...]


def _optional_settings_schema(schema):
    # The generated client treats a schema default as a required property on requests.
    for name in ContestSettings.model_fields:
        field = schema["properties"][name]
        default = field.pop("default")
        field["description"] = f"New contests default to {dumps(default)}."


class ContestSettings(WireModel):
    model_config = ConfigDict(json_schema_extra=_optional_settings_schema)

    format: ContestFormat = "acm"
    participation_mode: ParticipationMode = "individual"
    max_team_size: Annotated[int, Field(ge=2, le=5)] = 3
    is_rated: bool = False
    oi_scoring_mode: Literal["best", "last"] = "best"
    freeze_minutes: Annotated[int, Field(ge=0, le=2_147_483_647)] = 0
    public_standings: bool = True
    allow_upsolving: bool = True
    allowed_ip_cidrs: tuple[str, ...] = ()
    registration_mode: RegistrationMode = "open"

    @field_validator("allowed_ip_cidrs")
    @classmethod
    def validate_ip_networks(cls, entries: tuple[str, ...]) -> tuple[str, ...]:
        for entry in entries:
            # Keep single addresses and CIDRs as entered while validating both at the boundary.
            ip_network(entry, strict=False)
        return entries


class ContestScheduleFields(ContestSettings):
    key: ContestKey
    title: Annotated[str, Field(min_length=1, max_length=120)]
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    contest_format: Literal["ACM", "OI"] = Field(default="ACM", deprecated=True)
    agent_disabled: ContestAgentDisabled = True
    discussion_disabled: bool = True
    semantic_completion_enabled: bool = True

    @model_validator(mode="before")
    @classmethod
    def normalize_format(cls, values):
        if isinstance(values, dict):
            values = dict(values)
            legacy = values.get("contest_format")
            if "format" not in values and legacy in ("ACM", "OI"):
                values["format"] = legacy.lower()
            if values.get("format") in ("acm", "oi"):
                uppercase = values["format"].upper()
                if "contest_format" not in values:
                    values["contest_format"] = uppercase
                elif legacy in ("ACM", "OI") and legacy != uppercase:
                    raise ValueError("format and contest_format must agree")
        return values

    @model_validator(mode="after")
    def ordered_window(self):
        if not self.title.strip() or self.starts_at >= self.ends_at:
            raise ValueError("contest end must follow its start")
        validate_team_settings(self.participation_mode, self.format, self.registration_mode)
        return self


def validate_team_settings(mode: str, format: str, registration_mode: str) -> None:
    if mode == "team" and (format != "acm" or registration_mode == "contest_accounts_only"):
        raise ValueError("contest_team_requires_acm_and_regular_accounts")


class ContestSchedule(ContestScheduleFields):
    settled_at: AwareDatetime | None = Field(default=None, exclude_if=lambda value: value is None)
    unfrozen_at: AwareDatetime | None = None


class ContestSchedulePage(WireModel):
    items: tuple[ContestSchedule, ...]
    total: int
    as_of: AwareDatetime
    next_change_at: AwareDatetime | None


class ContestTeam(WireModel):
    id: UUID
    name: str
    members: tuple[PublicProfile, ...]


class ContestRegistration(WireModel):
    confirmed: bool
    can_cancel: bool
    team: ContestTeam | None = Field(default=None, exclude_if=lambda value: value is None)


class ContestRegistrationCaptcha(WireModel):
    captcha_id: UUID
    image_data_url: str


class ConfirmContestRegistration(WireModel):
    captcha_id: UUID
    captcha_code: SecretStr
    team_id: UUID | None = None
    password: ContestPassword | None = None


class ContestRegistrant(PublicProfile):
    temporary: bool
    registered_at: AwareDatetime | None


class ContestRegistrations(WireModel):
    items: tuple[ContestRegistrant, ...]
    total: int


class GenerateContestAccounts(WireModel):
    prefix: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,23}$")]
    count: Annotated[int, Field(strict=True, ge=1, le=200)]
    start: Annotated[int, Field(strict=True, ge=0, le=999999999)] = 1
    width: Annotated[int, Field(strict=True, ge=0, le=23)] = 0
    password_strategy: Literal["random", "default"] = "random"
    expires_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def valid_usernames(self):
        if (
            len(self.username(self.start)) < 3
            or len(self.username(self.start + self.count - 1)) > 24
        ):
            raise ValueError("generated username outside policy")
        return self

    def username(self, number: int) -> str:
        return self.prefix + str(number).zfill(self.width)


class ContestAccountCredential(WireModel):
    username: str
    initial_password: str = Field(repr=False)


class ContestAccountBatch(WireModel):
    expires_at: AwareDatetime
    accounts: tuple[ContestAccountCredential, ...]


class DisabledContestAccounts(WireModel):
    disabled: int


class ContestProblemSelection(WireModel):
    version_ids: Annotated[tuple[UUID, ...], Field(max_length=24)]

    @model_validator(mode="after")
    def distinct_versions(self):
        if len(set(self.version_ids)) != len(self.version_ids):
            raise ValueError("contest problems must be distinct")
        return self


class PublishContest(ContestScheduleFields, ContestProblemSelection):
    judge_node_group: Label | None = None
    version_ids: Annotated[tuple[UUID, ...], Field(max_length=24)] = ()
    password: ContestPassword | None = None


class ContestEditorPolicy(ContestProblemSelection, ContestSettings):
    judge_node_group: Label | None = None
    semantic_completion_enabled: bool
    agent_disabled: ContestAgentDisabled = True
    discussion_disabled: bool = True


class UpdateContestEditorPolicy(ContestEditorPolicy):
    password: ContestPassword | None = None


class ContestPolicyDetail(ContestEditorPolicy):
    password: str | None = Field(repr=False)
    titles: dict[UUID, str]
    slugs: dict[UUID, str] = Field(default_factory=dict)


class ContestEditorProblem(WireModel):
    attempted: bool = False
    attempts: int | None = None
    passed: int | None = None
    team_attempts: int | None = None
    team_solved: bool | None = None
    label: str
    version_id: UUID
    title: str
    status: Literal["unsolved", "solved", "upsolved"] = "unsolved"


class ContestProblemCell(WireModel):
    version_id: UUID
    solved: bool | None
    attempts: int
    pending: int
    frozen: bool
    first_blood: bool
    penalty_minutes: int | None
    score: int | float | None
    verdict: Verdict | None


class ContestStandingRow(WireModel):
    account_id: UUID | None
    username: str | None
    team: ContestTeam | None = Field(default=None, exclude_if=lambda value: value is None)
    rank: int
    solved: int | None
    penalty_minutes: int | None
    score: int | float | None
    cells: tuple[ContestProblemCell, ...]


class ContestStandings(WireModel):
    format: ContestFormat
    participation_mode: ParticipationMode = "individual"
    frozen: bool
    freeze_at: AwareDatetime | None
    version_ids: tuple[UUID, ...]
    rows: tuple[ContestStandingRow, ...]


class ContestReveal(WireModel):
    from_position: int
    to_position: int
    version_id: UUID
    row: ContestStandingRow


class ContestResolver(WireModel):
    initial: ContestStandings
    events: tuple[ContestReveal, ...]
    # Indexed by final display position, including entrants without reveal events.
    final_ranks: tuple[int, ...]


class ContestUnfreeze(WireModel):
    unfrozen_at: AwareDatetime


class ContestCaseResult(PublicCaseResult):
    points: int | float


class ContestSubmission(SubmissionSummary):
    score: int | float | None
    cases: tuple[ContestCaseResult, ...] | None


class ContestSubmissionPage(WireModel):
    items: tuple[ContestSubmission, ...]
    next_after: str | None


class ContestAgentAccess(WireModel):
    blocked_until: AwareDatetime | None
    next_start_at: AwareDatetime | None
    checked_at: AwareDatetime


ContestMessageText = Annotated[str, Field(min_length=1, max_length=3000, pattern=r"^[^\x00]+$")]


class ContestQuestion(WireModel):
    version_id: UUID | None = None
    text: ContestMessageText

    @field_validator("text", mode="before")
    @classmethod
    def trim_text(cls, value):
        return value.strip() if isinstance(value, str) else value


class ContestAnnouncement(ContestQuestion):
    pinned: bool = False
    edit_id: UUID | None = None
    expected_revision: int | None = None


class ContestReply(WireModel):
    text: ContestMessageText
    public: bool

    _trim = field_validator("text", mode="before")(ContestQuestion.trim_text)


class ContestMessageRef(WireModel):
    id: UUID
    revision: int


class ContestMessage(ContestMessageRef):
    version_id: UUID | None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    pinned: bool
    announcement: bool
    public: bool
    author: str | None
    team: str | None
    text: str
    reply: str | None
    unread: bool


class ContestInbox(WireModel):
    messages: tuple[ContestMessage, ...]
    unread_announcements: int
    unread_replies: int
    pending: int
    more: bool
