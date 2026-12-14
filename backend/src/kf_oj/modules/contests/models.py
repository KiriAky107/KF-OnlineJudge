from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from kf_oj.infra.db.base import Base


class RatedContest(Base):
    __tablename__ = "rated_contests"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    settled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    settled_by: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    payload_digest: Mapped[str] = mapped_column(String(64))
    participants: Mapped[int]
    teams: Mapped[int] = mapped_column(server_default="0")


class ContestRatingChange(Base):
    __tablename__ = "contest_rating_changes"
    __table_args__ = (UniqueConstraint("account_id", "round_number"),)

    contest_key: Mapped[str] = mapped_column(ForeignKey("rated_contests.key"), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    rank: Mapped[int]
    round_number: Mapped[int]
    old_rating: Mapped[int]
    new_rating: Mapped[int]
    internal_rating: Mapped[int]


class TeamRatingChange(Base):
    __tablename__ = "contest_team_rating_changes"

    contest_key: Mapped[str] = mapped_column(ForeignKey("rated_contests.key"), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id"), primary_key=True, index=True)
    rank: Mapped[int]
    solved: Mapped[int]
    old_rating: Mapped[int]
    new_rating: Mapped[int]


class ScheduledContest(Base):
    __tablename__ = "scheduled_contests"
    __table_args__ = (
        CheckConstraint("starts_at < ends_at", name="scheduled_contest_ordered_window"),
        CheckConstraint("format IN ('acm','oi')", name="format"),
        CheckConstraint("participation_mode IN ('individual', 'team')", name="participation_mode"),
        CheckConstraint("max_team_size BETWEEN 2 AND 5", name="max_team_size"),
        CheckConstraint(
            "participation_mode <> 'team' OR "
            "(format = 'acm' AND registration_mode <> 'contest_accounts_only')",
            name="team_requires_acm",
        ),
        CheckConstraint("oi_scoring_mode IN ('best','last')", name="oi_scoring_mode"),
        CheckConstraint("freeze_minutes >= 0", name="freeze_minutes"),
        CheckConstraint(
            "registration_mode IN ('open', 'password', 'contest_accounts_only')",
            name="registration_mode",
        ),
        CheckConstraint(
            "(registration_mode = 'password') = (password_ciphertext IS NOT NULL)",
            name="registration_password",
        ),
    )

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    format: Mapped[str] = mapped_column(String(3), server_default="acm")
    participation_mode: Mapped[str] = mapped_column(String(10), server_default="individual")
    max_team_size: Mapped[int] = mapped_column(server_default="3")
    is_rated: Mapped[bool] = mapped_column(server_default=false())
    oi_scoring_mode: Mapped[str] = mapped_column(String(4), server_default="best")
    freeze_minutes: Mapped[int] = mapped_column(server_default="0")
    unfrozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    registration_mode: Mapped[str] = mapped_column(String(21), server_default="open")
    password_ciphertext: Mapped[str | None] = mapped_column(Text, deferred=True)
    public_standings: Mapped[bool] = mapped_column(server_default=true())
    allow_upsolving: Mapped[bool] = mapped_column(server_default=true())
    allowed_ip_cidrs: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    agent_disabled: Mapped[bool] = mapped_column(server_default=true())
    discussion_disabled: Mapped[bool] = mapped_column(server_default=true())
    semantic_completion_enabled: Mapped[bool] = mapped_column(server_default=true())
    judge_node_group: Mapped[str | None] = mapped_column(String(32))

    @property
    def contest_format(self) -> str:
        return self.format.upper()


class ContestEditorProblem(Base):
    __tablename__ = "contest_editor_problems"
    __table_args__ = (UniqueConstraint("contest_key", "position"),)

    contest_key: Mapped[str] = mapped_column(
        ForeignKey("scheduled_contests.key", ondelete="CASCADE"), primary_key=True
    )
    version_id: Mapped[UUID] = mapped_column(
        ForeignKey("problem_versions.id"), primary_key=True, index=True
    )
    position: Mapped[int]


class ContestTeamRegistration(Base):
    __tablename__ = "contest_team_registrations"
    __table_args__ = (Index("ix_contest_team_registrations_team", "team_id", "contest_key"),)

    contest_key: Mapped[str] = mapped_column(ForeignKey("scheduled_contests.key"), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id"), primary_key=True)
    registered_by_account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))


class ContestEntrant(Base):
    __tablename__ = "contest_entrants"
    __table_args__ = (
        Index("ix_contest_entrants_contest", "contest_key"),
        Index(
            "ix_contest_entrants_team",
            "contest_key",
            "team_id",
            postgresql_where=text("team_id IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["contest_key", "team_id"],
            ["contest_team_registrations.contest_key", "contest_team_registrations.team_id"],
            ondelete="CASCADE",
        ),
    )

    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    contest_key: Mapped[str] = mapped_column(ForeignKey("scheduled_contests.key"), primary_key=True)
    team_id: Mapped[UUID | None]
    registered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )


class RegistrationCaptcha(Base):
    __tablename__ = "contest_registration_captchas"

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True
    )
    contest_key: Mapped[str] = mapped_column(
        ForeignKey("scheduled_contests.key", ondelete="CASCADE"), primary_key=True
    )
    captcha_id: Mapped[UUID]
    code_digest: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class ContestMessageRow(Base):
    __tablename__ = "contest_messages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["contest_key", "version_id"],
            ["contest_editor_problems.contest_key", "contest_editor_problems.version_id"],
        ),
        Index("ix_contest_messages_feed", "contest_key", "pinned", "updated_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    contest_key: Mapped[str] = mapped_column(ForeignKey("scheduled_contests.key"))
    version_id: Mapped[UUID | None]
    author_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    team_id: Mapped[UUID | None] = mapped_column(ForeignKey("teams.id"))
    moderator_id: Mapped[UUID | None] = mapped_column(ForeignKey("accounts.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revision: Mapped[int]
    announcement: Mapped[bool]
    pinned: Mapped[bool]
    public: Mapped[bool]
    text: Mapped[str] = mapped_column(Text)
    reply: Mapped[str | None] = mapped_column(Text)


class ContestMessageRead(Base):
    __tablename__ = "contest_message_reads"

    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    message_id: Mapped[UUID] = mapped_column(ForeignKey("contest_messages.id"), primary_key=True)
    revision: Mapped[int]
