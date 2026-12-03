"""Administrator mail configuration and registration delivery receipts."""

from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, SecretStr, StringConstraints, model_validator

from kf_oj.contracts.judging import WireModel

# One ASCII mailbox, normalized identically for delivery, lookup and uniqueness.
_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
Mailbox = Annotated[
    str,
    StringConstraints(max_length=254, pattern=rf"^{_ATOM}(?:\.{_ATOM})*@{_LABEL}(?:\.{_LABEL})+$"),
    AfterValidator(str.lower),
]

DEFAULT_HTML = (
    '<div lang="zh-CN"><h2>注册邮箱验证</h2><p>你的验证码是 '
    "<strong>{{code}}</strong>，{{expires_minutes}} 分钟内有效。</p>"
    "<p>如果你没有注册账号，可以忽略这封邮件。</p></div>"
)


class SmtpConfiguration(WireModel):
    enabled: bool = False
    verification_required: bool = False
    host: Annotated[str, Field(max_length=253, pattern=r"^[A-Za-z0-9.:-]*$")] = ""
    port: Annotated[int, Field(ge=1, le=65535)] = 587
    encryption: Literal["starttls", "tls", "none"] = "starttls"
    sender_name: Annotated[str, Field(max_length=100, pattern=r"^[^\x00-\x1f\x7f]*$")] = ""
    sender_email: Mailbox | None = None
    username: Annotated[str, Field(max_length=254, pattern=r"^[ -~]*$")] = ""
    html_template: Annotated[str, Field(min_length=1, max_length=16384)] = DEFAULT_HTML

    @model_validator(mode="after")
    def complete(self) -> Self:
        if self.verification_required and not self.enabled:
            raise ValueError("verification requires SMTP")
        if self.enabled and not (self.host and self.sender_email):
            raise ValueError("SMTP host and sender required")
        if self.username and self.encryption == "none":
            raise ValueError("SMTP authentication requires TLS")
        if "{{code}}" not in self.html_template:
            raise ValueError("code placeholder required")
        return self


class SaveSmtp(SmtpConfiguration):
    password: Annotated[SecretStr, Field(max_length=1024)] | None = None
    clear_password: bool = False


class AdminSmtp(SmtpConfiguration):
    password_configured: bool


class MailRecipient(WireModel):
    email: Mailbox


class CodeSent(WireModel):
    retry_after_seconds: int
