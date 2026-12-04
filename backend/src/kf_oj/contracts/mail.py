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
    '<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8" />'
    '<meta name="viewport" content="width=device-width,initial-scale=1.0" />'
    "<title>{{site_name}} 注册验证码</title></head>"
    '<body style="margin:0;padding:24px 12px;background-color:#f4f7fb;'
    "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,"
    "'PingFang SC','Microsoft YaHei',sans-serif;color:#1e293b;\">"
    '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">'
    '<tr><td align="center">'
    '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
    'style="max-width:520px;background-color:#ffffff;border:1px solid #e2e8f0;'
    'border-radius:12px;overflow:hidden;">'
    '<tr><td style="padding:20px 28px;border-bottom:1px solid #e2e8f0;background-color:#f8fafc;">'
    '<span style="display:inline-block;padding:4px 10px;border-radius:6px;background-color:#2563eb;'
    'color:#ffffff;font-weight:700;font-size:14px;letter-spacing:0.5px;">KF.</span>'
    '<span style="margin-left:8px;font-size:16px;font-weight:600;color:#0f172a;'
    'vertical-align:middle;">{{site_name}}</span></td></tr>'
    '<tr><td style="padding:28px;">'
    '<h1 style="margin:0 0 12px;font-size:18px;font-weight:600;color:#0f172a;">'
    "验证你的注册邮箱</h1>"
    '<p style="margin:0 0 20px;font-size:14px;line-height:1.6;color:#475569;">'
    "你正在注册 <strong>{{site_name}}</strong> 账号，请在页面中输入以下验证码完成验证：</p>"
    '<div style="margin:0 0 20px;padding:18px 20px;text-align:center;background-color:#eff6ff;'
    'border:1px solid #bfdbfe;border-radius:10px;">'
    '<span style="font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;'
    'font-size:30px;font-weight:700;letter-spacing:8px;color:#1d4ed8;">{{code}}</span></div>'
    '<p style="margin:0 0 8px;font-size:13px;line-height:1.6;color:#64748b;">'
    "验证码将在 <strong>{{expires_minutes}} 分钟</strong>内有效，且仅可使用一次。</p>"
    '<p style="margin:0;font-size:13px;line-height:1.6;color:#94a3b8;">'
    "如果这不是你本人的操作，请忽略此邮件。</p></td></tr>"
    '<tr><td style="padding:14px 28px;border-top:1px solid #f1f5f9;background-color:#f8fafc;'
    'font-size:12px;color:#94a3b8;text-align:center;">'
    "此邮件由 {{site_name}} 系统自动发送，请勿直接回复。</td></tr>"
    "</table></td></tr></table></body></html>"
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
