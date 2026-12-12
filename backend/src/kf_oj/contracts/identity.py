from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, SecretStr, StrictBool, StringConstraints

from kf_oj.contracts.judging import Digest, Identifier, WireModel
from kf_oj.contracts.mail import Mailbox

AVATAR_BYTE_LIMIT = 2 * 1024 * 1024
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128


Username = Annotated[str, Field(strict=True, pattern=r"^[a-z0-9_]{3,24}$")]
EmailCode = Annotated[str, Field(pattern=r"^[0-9]{6}$")]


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
    code: EmailCode | None = Field(default=None, repr=False)
    nickname: Nickname = None


class UpdateNickname(WireModel):
    nickname: Nickname


class UpdateSignature(WireModel):
    signature: (
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True, max_length=160, pattern=r"^[^\x00-\x1f\x7f]*$"
            ),
            AfterValidator(lambda value: value or None),
        ]
        | None
    )


class BindEmail(WireModel):
    email: Mailbox
    current_password: AccountPassword
    code: EmailCode | None = Field(default=None, repr=False)


class ChangePassword(WireModel):
    new_password: AccountPassword
    old_password: AccountPassword | None = None
    code: EmailCode | None = Field(default=None, repr=False)


class AccountSecurityPolicy(WireModel):
    email_verification_required: bool


class ProfilePrivacy(WireModel):
    profile_private: bool


class ProfileSectionVisibility(WireModel):
    public_notes: StrictBool = False
    public_submissions: StrictBool = True
    public_achievements: StrictBool = True


class UpdateProfileSectionVisibility(ProfileSectionVisibility):
    public_notes: StrictBool = Field(default_factory=lambda: False)
    public_submissions: StrictBool = Field(default_factory=lambda: True)
    public_achievements: StrictBool = Field(default_factory=lambda: True)


class PublicProfile(WireModel):
    avatar_id: Identifier | None = None
    username: str
    nickname: str | None
    signature: str | None = None


class PublicRegistration(WireModel):
    enabled: bool


class RegistrationPolicy(PublicRegistration, AccountSecurityPolicy):
    pass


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
    contest_temp_key: str | None


class ManagedAccounts(WireModel):
    items: tuple[ManagedAccount, ...]
    next_offset: int | None


class ChangeAuthority(WireModel):
    role: AccountRole | None = None
    disabled: bool | None = None
    muted: bool | None = None


class CurrentUser(PublicProfile, ProfileSectionVisibility):
    email: str | None = None
    profile_private: bool = False
    role: AccountRole = "user"
    muted: bool = False
    id: Identifier
    capabilities: AccountCapabilities = Field(default_factory=AccountCapabilities)


class LoginResponse(WireModel):
    user: CurrentUser
    expires_at: datetime
    csrf_token: Digest = Field(repr=False)
