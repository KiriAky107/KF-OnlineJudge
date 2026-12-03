from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, SecretStr, StringConstraints

from kf_oj.contracts.judging import Digest, Identifier, WireModel
from kf_oj.contracts.mail import Mailbox

AVATAR_BYTE_LIMIT = 2 * 1024 * 1024
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128


Username = Annotated[str, Field(strict=True, pattern=r"^[a-z0-9_]{3,24}$")]


AccountPassword = Annotated[
    SecretStr, Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)
]


class LoginRequest(WireModel):
    username: Username
    password: AccountPassword


Nickname = (
    Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=40, pattern=r"^[^\x00-\x1f\x7f]*$"),
        AfterValidator(lambda value: value or None),
    ]
    | None
)


class RegisterRequest(LoginRequest):
    email: Mailbox | None = None
    code: Annotated[str, Field(pattern=r"^[0-9]{6}$")] | None = None
    nickname: Nickname = None


class UpdateNickname(WireModel):
    nickname: Nickname


class ChangePassword(WireModel):
    old_password: AccountPassword
    new_password: AccountPassword


class ProfilePrivacy(WireModel):
    profile_private: bool


class PublicProfile(WireModel):
    avatar_id: Identifier | None = None
    username: str
    nickname: str | None


class RegistrationPolicy(WireModel):
    email_verification_required: bool
    enabled: bool


class AccountCapabilities(WireModel):
    schema_version: Literal[1] = 1
    problem_maintenance: bool = False
    authorization_version: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")] = "1"


AccountRole = Literal["user", "problem_admin", "admin", "super_admin"]


class ManagedAccount(PublicProfile):
    id: Identifier
    email: str | None = None
    role: AccountRole
    disabled: bool
    muted: bool


class ManagedAccounts(WireModel):
    items: tuple[ManagedAccount, ...]
    next_offset: int | None


class ChangeAuthority(WireModel):
    role: AccountRole | None = None
    disabled: bool | None = None
    muted: bool | None = None


class CurrentUser(PublicProfile):
    profile_private: bool = False
    role: AccountRole = "user"
    muted: bool = False
    id: Identifier
    capabilities: AccountCapabilities = Field(default_factory=AccountCapabilities)


class LoginResponse(WireModel):
    user: CurrentUser
    expires_at: datetime
    csrf_token: Digest = Field(repr=False)
