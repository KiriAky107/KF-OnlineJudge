"""Administrator requests and per-record results for ordinary account creation."""

from typing import Annotated, Literal, Self

from pydantic import Field, SecretStr, model_validator

from kf_oj.contracts.identity import AccountPassword, Nickname, Username
from kf_oj.contracts.judging import WireModel
from kf_oj.contracts.mail import Mailbox

MAX_ACCOUNTS = 100


class SetBatchPassword(WireModel):
    password: AccountPassword


class BatchPasswordStatus(WireModel):
    configured: bool


class BatchPasswordDetail(BatchPasswordStatus):
    password: str | None = Field(repr=False)


class ImportAccounts(WireModel):
    csv_text: Annotated[SecretStr, Field(min_length=1, max_length=65536)]
    preview: bool = False


class ImportedAccount(WireModel):
    username: Username
    nickname: Nickname = None
    email: Mailbox | None = None
    password: AccountPassword | None = None


class GenerateAccounts(WireModel):
    prefix: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,23}$")]
    start: Annotated[int, Field(strict=True, ge=0, le=999999999)]
    end: Annotated[int, Field(strict=True, ge=0, le=999999999)]
    width: Annotated[int, Field(strict=True, ge=0, le=23)] = 0
    password_strategy: Literal["default", "random"]

    @model_validator(mode="after")
    def bounded_range(self) -> Self:
        if not 1 <= self.end - self.start + 1 <= MAX_ACCOUNTS:
            raise ValueError("invalid account range")
        if len(self.username(self.start)) < 3 or len(self.username(self.end)) > 24:
            raise ValueError("generated username outside policy")
        return self

    def username(self, number: int) -> str:
        return self.prefix + str(number).zfill(self.width)


class AccountRow(WireModel):
    row: int
    username: str | None = None
    status: Literal["ready", "created", "skipped", "error"]
    reason: (
        Literal[
            "invalid_columns",
            "invalid_csv",
            "invalid_username",
            "invalid_password",
            "invalid_nickname",
            "invalid_email",
            "missing_default",
            "username_taken",
            "email_taken",
        ]
        | None
    ) = None


class GeneratedAccountRow(AccountRow):
    initial_password: str | None = Field(default=None, repr=False)
