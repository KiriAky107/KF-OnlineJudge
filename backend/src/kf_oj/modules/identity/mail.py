"""Registration mail settings, SMTP delivery and database-backed one-time codes."""

import asyncio
import hashlib
import hmac
import math
import secrets
import smtplib
import ssl
from datetime import timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr
from sqlalchemy import delete, func, select, update

from kf_oj.contracts.mail import AdminSmtp, SaveSmtp, SmtpConfiguration
from kf_oj.modules.identity.models import MailSettings, RegistrationCode
from kf_oj.modules.identity.public import AdministrationPort, Principal

EXPIRES_MINUTES = 10
RESEND_SECONDS = 60


class MailUnavailable(Exception):
    pass


class MailConfigurationError(ValueError):
    pass


class VerificationDisabled(Exception):
    pass


class InvalidCode(Exception):
    pass


class MailLimited(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after


def deliver(config: SmtpConfiguration, password: str, recipient: str, code: str) -> None:
    message = EmailMessage()
    message["From"] = Address(config.sender_name, addr_spec=config.sender_email)
    message["To"] = recipient
    message["Subject"] = "KF OnlineJudge · 注册邮箱验证码"
    message.set_content(f"你的验证码是 {code}，{EXPIRES_MINUTES} 分钟内有效。")
    html = config.html_template.replace("{{code}}", code).replace(
        "{{expires_minutes}}", str(EXPIRES_MINUTES)
    )
    message.add_alternative(html, subtype="html")
    context = ssl.create_default_context()
    try:
        connection = (
            smtplib.SMTP_SSL(config.host, config.port, timeout=5, context=context)
            if config.encryption == "tls"
            else smtplib.SMTP(config.host, config.port, timeout=5)
        )
        with connection as smtp:
            if config.encryption == "starttls":
                smtp.starttls(context=context)
            if config.username:
                smtp.login(config.username, password)
            smtp.send_message(message)
    except (OSError, ValueError, smtplib.SMTPException):
        # SMTP replies may contain authentication material. Never propagate them.
        raise MailUnavailable("SMTP delivery failed") from None


class RegistrationMail:
    def __init__(self, sessions, authority: AdministrationPort, key: SecretStr | None):
        self.sessions = sessions
        self.authority = authority
        self.key = key

    def _key(self) -> bytes:
        if not self.key:
            raise MailUnavailable("SMTP encryption key unavailable")
        key = self.key.get_secret_value().encode()
        try:
            Fernet(key)
        except ValueError:
            raise MailUnavailable("SMTP encryption key unavailable") from None
        return key

    def _digest(self, email: str, code: str, nonce) -> bytes:
        return hmac.digest(self._key(), f"register:{nonce}:{email}:{code}".encode(), "sha256")

    @staticmethod
    def _view(row: MailSettings) -> AdminSmtp:
        return AdminSmtp(
            **row.configuration, password_configured=row.password_ciphertext is not None
        )

    async def settings(self, principal: Principal, body: SaveSmtp | None = None) -> AdminSmtp:
        async with self.sessions.begin() as db:
            await self.authority.require_administrator(db, principal)
            row = await db.get(MailSettings, 1, with_for_update=body is not None)
            if body is not None:
                config = body.model_dump(exclude={"password", "clear_password"})
                new_password = body.password.get_secret_value() if body.password else ""
                old = self._view(row)
                if body.clear_password:
                    row.password_ciphertext = None
                elif new_password:
                    if not new_password.isascii():
                        raise MailConfigurationError("SMTP password must be ASCII")
                    row.password_ciphertext = Fernet(self._key()).encrypt(new_password.encode())
                elif old.password_configured and (
                    (old.host, old.port, old.encryption, old.username)
                    != (body.host, body.port, body.encryption, body.username)
                ):
                    raise MailConfigurationError("reenter password for changed SMTP destination")
                if body.enabled and body.username and not row.password_ciphertext:
                    raise MailConfigurationError("SMTP password required")
                if body.verification_required:
                    self._key()
                if old.verification_required and not body.verification_required:
                    await db.execute(delete(RegistrationCode))
                row.configuration = config
            return self._view(row)

    async def required(self, db, *, lock=False) -> bool:
        query = select(MailSettings.configuration).where(MailSettings.id == 1)
        config = await db.scalar(query.with_for_update(read=True) if lock else query)
        return config.get("verification_required", False)

    def _password(self, row: MailSettings) -> str:
        if not row.password_ciphertext:
            return ""
        try:
            return Fernet(self._key()).decrypt(row.password_ciphertext).decode()
        except InvalidToken:
            raise MailUnavailable("SMTP encryption key unavailable") from None

    async def test(self, principal: Principal, recipient: str) -> None:
        async with self.sessions.begin() as db:
            await self.authority.require_administrator(db, principal)
            row = await db.get(MailSettings, 1)
            config = self._view(row)
            if not config.enabled:
                raise MailConfigurationError("SMTP disabled")
            password = self._password(row)
        await asyncio.to_thread(deliver, config, password, recipient, self.new_code())

    @staticmethod
    def new_code() -> str:
        return f"{secrets.randbelow(1000000):06d}"

    async def issue(self, email: str, peer: str) -> None:
        code, nonce = self.new_code(), uuid4()
        peer_hash = hashlib.sha256(peer.encode()).hexdigest()
        async with self.sessions.begin() as db:
            # Serialize reservations across processes, release the lock before SMTP I/O.
            row = await db.get(MailSettings, 1, with_for_update=True)
            config = self._view(row)
            if not config.verification_required:
                raise VerificationDisabled
            password = self._password(row)
            now = await db.scalar(select(func.clock_timestamp()))
            await db.execute(
                delete(RegistrationCode).where(
                    RegistrationCode.sent_at <= now - timedelta(minutes=EXPIRES_MINUTES)
                )
            )
            last = await db.scalar(
                select(func.max(RegistrationCode.sent_at)).where(RegistrationCode.email == email)
            )
            if last and (delay := RESEND_SECONDS - (now - last).total_seconds()) > 0:
                raise MailLimited(math.ceil(delay))
            count = select(func.count()).select_from(RegistrationCode)
            if (
                await db.scalar(count.where(RegistrationCode.peer_hash == peer_hash)) >= 10
                or await db.scalar(count) >= 500
            ):
                raise MailLimited(EXPIRES_MINUTES * 60)
            await db.execute(
                update(RegistrationCode).where(RegistrationCode.email == email).values(digest=None)
            )
            db.add(
                RegistrationCode(
                    id=nonce,
                    email=email,
                    peer_hash=peer_hash,
                    sent_at=now,
                    digest=self._digest(email, code, nonce),
                    attempts_left=5,
                )
            )
        try:
            await asyncio.to_thread(deliver, config, password, email, code)
        except MailUnavailable:
            async with self.sessions.begin() as db:
                await db.execute(
                    update(RegistrationCode).where(RegistrationCode.id == nonce).values(digest=None)
                )
            raise

    async def consume(self, db, email: str | None, code: str | None) -> bool:
        if not email or not code:
            return False
        row = await db.scalar(
            select(RegistrationCode)
            .where(
                RegistrationCode.email == email,
                RegistrationCode.digest.is_not(None),
                RegistrationCode.attempts_left > 0,
                RegistrationCode.sent_at
                > func.clock_timestamp() - timedelta(minutes=EXPIRES_MINUTES),
            )
            .with_for_update()
        )
        if row is None:
            return False
        if not hmac.compare_digest(row.digest, self._digest(email, code, row.id)):
            row.attempts_left -= 1
            return False
        row.digest = None
        return True
