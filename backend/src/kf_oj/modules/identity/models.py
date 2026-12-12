"""Identity-owned persistent account and revocable session records."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from kf_oj.infra.db.base import Base
from kf_oj.infra.db.columns import CreatedAt


class AuthorityGuard(Base):
    """Migration-owned singleton; runtime roles have no access."""

    __tablename__ = "identity_authority_guard"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("generation >= 0", name="generation"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    generation: Mapped[int] = mapped_column(BigInteger, server_default="0")


class Account(CreatedAt, Base):
    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint("username ~ '^[a-z0-9_]{3,24}$'", name="canonical_username"),
        CheckConstraint("char_length(password_hash) BETWEEN 40 AND 256", name="password_hash_size"),
        CheckConstraint("authorization_version >= 1", name="authorization_version"),
        CheckConstraint(
            "role IN ('user','problem_admin','admin','super_admin') "
            "AND is_administrator = (role IN ('admin','super_admin'))",
            name="role",
        ),
        CheckConstraint(
            "(contest_temp_key IS NULL) = (expires_at IS NULL)", name="contest_expiration"
        ),
        Index(
            "ix_accounts_contest_temp_key",
            "contest_temp_key",
            postgresql_where=text("contest_temp_key IS NOT NULL"),
        ),
        CheckConstraint("(avatar_id IS NULL) = (avatar_data IS NULL)", name="avatar"),
        Index(
            "ix_accounts_active_administrators",
            "id",
            postgresql_where=text("is_administrator AND enabled"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(24), unique=True)
    nickname: Mapped[str | None] = mapped_column(String(40))
    signature: Mapped[str | None] = mapped_column(String(160))
    profile_private: Mapped[bool] = mapped_column(Boolean, server_default="false")
    public_notes: Mapped[bool] = mapped_column(Boolean, server_default="false")
    public_submissions: Mapped[bool] = mapped_column(Boolean, server_default="true")
    public_achievements: Mapped[bool] = mapped_column(Boolean, server_default="true")
    avatar_id: Mapped[UUID | None] = mapped_column(unique=True)
    avatar_data: Mapped[bytes | None] = mapped_column(deferred=True)
    role: Mapped[str] = mapped_column(String(16), server_default="user")
    muted: Mapped[bool] = mapped_column(Boolean, server_default="false")
    email: Mapped[str | None] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default="true")
    contest_temp_key: Mapped[str | None] = mapped_column(ForeignKey("scheduled_contests.key"))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_administrator: Mapped[bool] = mapped_column(Boolean, server_default="false")
    authorization_version: Mapped[int] = mapped_column(BigInteger, server_default="1")


class AccountChange(CreatedAt, Base):
    __tablename__ = "identity_account_changes"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    previous: Mapped[dict] = mapped_column(JSONB)
    current: Mapped[dict] = mapped_column(JSONB)


class Session(CreatedAt, Base):
    __tablename__ = "sessions"
    __table_args__ = (
        CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="token_digest"),
        CheckConstraint("csrf_hash ~ '^[0-9a-f]{64}$'", name="csrf_digest"),
        CheckConstraint("expires_at > created_at", name="expiry"),
        Index("ix_sessions_account_expiry", "account_id", "expires_at"),
    )

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    csrf_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LoginThrottle(Base):
    __tablename__ = "login_throttles"
    __table_args__ = (
        CheckConstraint("bucket_hash ~ '^[0-9a-f]{64}$'", name="bucket_digest"),
        CheckConstraint("attempts BETWEEN 1 AND 10", name="attempt_budget"),
        Index("ix_login_throttles_reset", "reset_at"),
    )

    bucket_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    attempts: Mapped[int]
    reset_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MailSettings(Base):
    __tablename__ = "identity_mail_settings"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    configuration: Mapped[dict] = mapped_column(JSONB)
    password_ciphertext: Mapped[bytes | None]


class RegistrationCode(Base):
    __tablename__ = "registration_codes"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), index=True)
    peer_hash: Mapped[str] = mapped_column(String(64), index=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    digest: Mapped[bytes | None]
    attempts_left: Mapped[int] = mapped_column(SmallInteger)
    scope: Mapped[str] = mapped_column(String(48), server_default="register")


class RegistrationSettings(Base):
    __tablename__ = "identity_registration_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("default_locale IN ('zh-CN', 'en-US')", name="locale"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    enabled: Mapped[bool | None]
    site_name: Mapped[str] = mapped_column(String(64), server_default="KF OnlineJudge")
    site_subtitle: Mapped[str] = mapped_column(String(120), server_default="")
    footer_copyright: Mapped[str | None] = mapped_column(String(160))
    icp_number: Mapped[str] = mapped_column(String(64), server_default="")
    police_filing_number: Mapped[str] = mapped_column(String(64), server_default="")
    police_filing_url: Mapped[str | None] = mapped_column(String(2083))
    footer_note: Mapped[str] = mapped_column(String(320), server_default="")
    default_locale: Mapped[str] = mapped_column(String(5), server_default="zh-CN")


class SiteBrandImage(Base):
    __tablename__ = "identity_site_brand_images"
    __table_args__ = (CheckConstraint("kind IN ('logo', 'favicon')", name="kind"),)

    kind: Mapped[str] = mapped_column(String(7), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64))
    media_type: Mapped[str] = mapped_column(String(32))
    content: Mapped[bytes]


class BatchSettings(Base):
    __tablename__ = "identity_batch_settings"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    password_ciphertext: Mapped[bytes | None]
