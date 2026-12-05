from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, SmallInteger, String, false
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from kf_oj.infra.db.base import Base


class RejudgeJob(Base):
    __tablename__ = "rejudge_jobs"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    trigger: Mapped[str] = mapped_column(String(24))
    filters: Mapped[dict] = mapped_column(JSONB)
    target_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("problem_versions.id"))
    scope: Mapped[str | None] = mapped_column(String(20))
    system_submission_id: Mapped[UUID | None] = mapped_column(ForeignKey("submissions.id"))
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("accounts.id"))
    reason: Mapped[str] = mapped_column(String(400))
    total_count: Mapped[int]
    enqueued_count: Mapped[int]
    completed_count: Mapped[int]
    skipped_count: Mapped[int]
    status: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    dispatch_after: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RejudgeTarget(Base):
    __tablename__ = "rejudge_targets"

    job_id: Mapped[UUID] = mapped_column(ForeignKey("rejudge_jobs.id"), primary_key=True)
    submission_id: Mapped[UUID] = mapped_column(ForeignKey("submissions.id"), primary_key=True)
    original_evaluation_id: Mapped[UUID] = mapped_column(ForeignKey("evaluations.id"))
    evaluation_id: Mapped[UUID | None] = mapped_column(ForeignKey("evaluations.id"))
    finished: Mapped[bool] = mapped_column(server_default=false())
    skipped: Mapped[bool] = mapped_column(server_default=false())


class RejudgeSettings(Base):
    __tablename__ = "rejudge_settings"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    enabled: Mapped[bool]
    updated_by: Mapped[UUID | None] = mapped_column(ForeignKey("accounts.id"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
