"""Platform creates initial rows; Coordinator exclusively advances execution."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    FetchedValue,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.schema import conv

from kf_oj.infra.db.base import Base
from kf_oj.infra.db.columns import CreatedAt


class Submission(CreatedAt, Base):
    __tablename__ = "submissions"
    __table_args__ = (
        UniqueConstraint("account_id", "idempotency_key"),
        UniqueConstraint("id", "problem_version_id"),
        CheckConstraint("language IN ('c17','cpp20','python313','java21')", name="language"),
        CheckConstraint("request_digest ~ '^[0-9a-f]{64}$'", name="request_digest"),
        ForeignKeyConstraint(
            ["problem_version_id", "problem_id"],
            ["problem_versions.id", "problem_versions.problem_id"],
        ),
        ForeignKeyConstraint(
            ["source_digest", "artifact_state"], ["artifacts.digest", "artifacts.state"]
        ),
        ForeignKeyConstraint(
            ["contest_key", "problem_version_id"],
            ["contest_editor_problems.contest_key", "contest_editor_problems.version_id"],
            name="fk_submissions_contest_problem",
        ),
        CheckConstraint("NOT upsolving OR contest_key IS NOT NULL", name="upsolving_contest"),
        Index(
            "ix_submissions_contest_history",
            "contest_key",
            "created_at",
            "id",
            postgresql_where=text("contest_key IS NOT NULL"),
        ),
        Index("ix_submissions_account_history", "account_id", "created_at", "id"),
        Index("ix_submissions_problem_id", "problem_id"),
        Index(
            "ix_submissions_owned_problem_history",
            "account_id",
            "problem_version_id",
            text("created_at DESC"),
            text("id DESC"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    problem_id: Mapped[UUID]
    problem_version_id: Mapped[UUID]
    language: Mapped[str] = mapped_column(String(16))
    source_digest: Mapped[str] = mapped_column(String(64))
    artifact_state: Mapped[str] = mapped_column(String(8), Computed("'ready'", persisted=True))
    idempotency_key: Mapped[UUID]
    request_digest: Mapped[str] = mapped_column(String(64))
    contest_key: Mapped[str | None] = mapped_column(String(80))
    team_id: Mapped[UUID | None] = mapped_column(ForeignKey("teams.id"))
    upsolving: Mapped[bool] = mapped_column(server_default=false())


class SelfTest(CreatedAt, Base):
    __tablename__ = "self_tests"
    __table_args__ = (
        UniqueConstraint("account_id", "idempotency_key", name="uq_self_tests_idempotency"),
        UniqueConstraint("id", "problem_version_id", name="uq_self_tests_version"),
        ForeignKeyConstraint(
            ["problem_version_id", "problem_id"],
            ["problem_versions.id", "problem_versions.problem_id"],
        ),
        ForeignKeyConstraint(
            ["source_digest", "artifact_state"],
            ["artifacts.digest", "artifacts.state"],
            name="fk_self_tests_source",
        ),
        ForeignKeyConstraint(
            ["stdin_digest", "artifact_state"],
            ["artifacts.digest", "artifacts.state"],
            name="fk_self_tests_stdin",
        ),
        ForeignKeyConstraint(
            ["empty_digest", "artifact_state"],
            ["artifacts.digest", "artifacts.state"],
            name="fk_self_tests_empty",
        ),
        CheckConstraint("stdin_bytes BETWEEN 0 AND 65536", name="stdin_bytes"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"), index=True)
    problem_id: Mapped[UUID]
    problem_version_id: Mapped[UUID]
    language: Mapped[str] = mapped_column(String(16))
    source_digest: Mapped[str] = mapped_column(String(64))
    contest_key: Mapped[str | None] = mapped_column(ForeignKey("scheduled_contests.key"))
    stdin_digest: Mapped[str] = mapped_column(String(64))
    stdin_bytes: Mapped[int] = mapped_column(BigInteger)
    interaction_transcript: Mapped[list[dict] | None] = mapped_column(JSONB(none_as_null=True))
    transcript_truncated: Mapped[bool] = mapped_column(server_default=false())
    empty_digest: Mapped[str] = mapped_column(
        String(64),
        Computed(
            "'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'", persisted=True
        ),
    )
    artifact_state: Mapped[str] = mapped_column(String(8), Computed("'ready'", persisted=True))
    idempotency_key: Mapped[UUID]
    request_digest: Mapped[str] = mapped_column(String(64))


class SelfTestPublicComparison(Base):
    __tablename__ = "self_test_public_comparisons"
    __table_args__ = (
        CheckConstraint("ordinal BETWEEN 0 AND 65535", name="ordinal"),
        CheckConstraint("expected_digest ~ '^[0-9a-f]{64}$'", name="expected_digest"),
    )

    self_test_id: Mapped[UUID] = mapped_column(
        ForeignKey("self_tests.id", ondelete="CASCADE"), primary_key=True
    )
    ordinal: Mapped[int]
    expected_digest: Mapped[str] = mapped_column(String(64))
    diagnostic_request_id: Mapped[UUID | None]


class Evaluation(CreatedAt, Base):
    __tablename__ = "evaluations"
    __table_args__ = (
        CheckConstraint(
            "(submission_id IS NULL) <> (self_test_id IS NULL)", name="execution_owner"
        ),
        ForeignKeyConstraint(
            ["self_test_id", "problem_version_id"],
            ["self_tests.id", "self_tests.problem_version_id"],
            name="fk_evaluations_self_test",
        ),
        UniqueConstraint("id", "problem_version_id"),
        ForeignKeyConstraint(
            ["current_attempt_id", "id"],
            ["judge_attempts.id", "judge_attempts.evaluation_id"],
            name="fk_evaluations_current_attempt",
            use_alter=True,
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "state IN ('queued','claimed','compiling','running','cancelling',"
            "'finished','cancelled','failed')",
            name="state",
        ),
        CheckConstraint("fencing_version >= 0", name="fence"),
        CheckConstraint("max_attempts BETWEEN 1 AND 5", name="max_attempts"),
        CheckConstraint("attempts_count BETWEEN 0 AND max_attempts", name="attempts_count"),
        CheckConstraint(
            "state NOT IN ('claimed','compiling','running','cancelling') "
            "OR current_attempt_id IS NOT NULL",
            name="active_attempt",
        ),
        Index("ix_evaluations_recovery", "state", "not_before", "id"),
        CheckConstraint(
            "(rejudge_operation_id IS NOT NULL OR rejudge_actor_id IS NULL) "
            "AND (rejudge_operation_id IS NULL OR submission_id IS NOT NULL) "
            "AND (submission_id IS NOT NULL OR is_current)",
            name="rejudge_binding",
        ),
        Index(
            "uq_evaluations_current_submission",
            "submission_id",
            unique=True,
            postgresql_where=text("submission_id IS NOT NULL AND is_current"),
        ),
        Index(
            "uq_evaluations_original_submission",
            "submission_id",
            unique=True,
            postgresql_where=text("submission_id IS NOT NULL AND rejudge_operation_id IS NULL"),
        ),
        UniqueConstraint(
            "submission_id", "rejudge_operation_id", name="uq_evaluations_rejudge_operation"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    submission_id: Mapped[UUID | None] = mapped_column(ForeignKey("submissions.id"))
    self_test_id: Mapped[UUID | None] = mapped_column(unique=True)
    is_current: Mapped[bool] = mapped_column(server_default=text("true"))
    rejudge_operation_id: Mapped[UUID | None]
    rejudge_actor_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("accounts.id", name="fk_evaluations_rejudge_actor")
    )
    problem_version_id: Mapped[UUID] = mapped_column(ForeignKey("problem_versions.id"))
    priority: Mapped[int] = mapped_column(SmallInteger, server_default="4")
    dead_lettered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String(16), server_default="queued")
    fencing_version: Mapped[int] = mapped_column(BigInteger, server_default="0")
    attempts_count: Mapped[int] = mapped_column(server_default="0")
    max_attempts: Mapped[int] = mapped_column(server_default="3")
    current_attempt_id: Mapped[UUID | None]
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    verdict: Mapped[str | None] = mapped_column(String(32))
    failure_code: Mapped[str | None] = mapped_column(String(32))
    final_report: Mapped[dict | None] = mapped_column(JSONB)
    final_report_digest: Mapped[str | None] = mapped_column(String(64))


class JudgeRouter(Base):
    __tablename__ = "judge_router"
    __table_args__ = (
        CheckConstraint("singleton", name=conv("judge_router_singleton_check")),
        CheckConstraint(
            "mode IN ('compat','shadow','dynamic')", name=conv("judge_router_mode_check")
        ),
        CheckConstraint(
            "strategy IN ('observe','score','fair','immediate')",
            name=conv("judge_router_strategy_check"),
        ),
    )
    singleton: Mapped[bool] = mapped_column(primary_key=True, server_default=text("true"))
    mode: Mapped[str] = mapped_column(Text)
    strategy: Mapped[str] = mapped_column(Text, server_default="observe")
    revision: Mapped[int] = mapped_column(BigInteger, server_default="1")


class JudgeNodeHealth(Base):
    __tablename__ = "judge_node_health"
    __table_args__ = (
        CheckConstraint("revision > 0", name=conv("judge_node_health_revision_check")),
        CheckConstraint("failures >= 0", name=conv("judge_node_health_failures_check")),
        CheckConstraint(
            "cooldown BETWEEN 30 AND 300", name=conv("judge_node_health_cooldown_check")
        ),
        CheckConstraint("recovery BETWEEN 0 AND 2", name=conv("judge_node_health_recovery_check")),
        CheckConstraint(
            "probe_id IS NULL OR open_until IS NOT NULL", name=conv("judge_node_health_check")
        ),
    )
    node_id: Mapped[UUID] = mapped_column(ForeignKey("judge_nodes.node_id"), primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger, server_default="1")
    failures: Mapped[int] = mapped_column(server_default="0")
    open_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cooldown: Mapped[int] = mapped_column(server_default="30")
    probe_id: Mapped[UUID | None] = mapped_column(ForeignKey("judge_attempts.id"))
    recovery: Mapped[int] = mapped_column(server_default="0")
    last_grant: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_reset: Mapped[UUID | None]


class JudgeNode(CreatedAt, Base):
    __tablename__ = "judge_nodes"
    __table_args__ = (
        CheckConstraint(
            "control_version IN (1,2) AND session_epoch >= 0 AND policy_revision > 0 AND "
            "weight BETWEEN 10 AND 200 AND desired_mode IN "
            "('online','drain','maintenance','disabled')",
            name="control",
        ),
        CheckConstraint(
            "workload IN ('any','contest_only','daily_only')",
            name=conv("judge_nodes_workload_check"),
        ),
        CheckConstraint("status IN ('online','draining','offline','disabled')", name="status"),
        CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="token_digest"),
        CheckConstraint(
            "max_concurrency BETWEEN 1 AND 64 AND active_jobs BETWEEN 0 AND max_concurrency",
            name="slots",
        ),
    )

    # node_id is also the immutable worker_id used by judge_attempts.
    control_version: Mapped[int] = mapped_column(server_default="1")
    session_epoch: Mapped[int] = mapped_column(BigInteger, server_default="0")
    desired_mode: Mapped[str] = mapped_column(String(16), server_default="online")
    policy_revision: Mapped[int] = mapped_column(BigInteger, server_default="1")
    weight: Mapped[int] = mapped_column(server_default="100")
    workload: Mapped[str] = mapped_column(String(16), server_default="any")
    allowed_languages: Mapped[list] = mapped_column(JSONB, server_default="[]")
    trusted_tags: Mapped[list] = mapped_column(JSONB, server_default="[]")
    resource_template: Mapped[dict | None] = mapped_column(JSONB)
    node_id: Mapped[UUID] = mapped_column(primary_key=True)
    display_name: Mapped[str] = mapped_column(String(80))
    token_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), server_default="offline")
    drain_requested: Mapped[bool] = mapped_column(server_default=text("false"))
    max_concurrency: Mapped[int]
    active_jobs: Mapped[int] = mapped_column(server_default="0")
    cpu_usage_pct: Mapped[float | None]
    memory_used_mb: Mapped[int | None] = mapped_column(BigInteger)
    memory_total_mb: Mapped[int | None] = mapped_column(BigInteger)
    supported_languages: Mapped[list] = mapped_column(JSONB, server_default="[]")
    supports_spj: Mapped[bool] = mapped_column(server_default=text("false"))
    supports_interactive: Mapped[bool] = mapped_column(server_default=text("false"))
    capabilities: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JudgeEnrollment(CreatedAt, Base):
    __tablename__ = "judge_node_enrollments"
    __table_args__ = (
        CheckConstraint(
            "ticket_hash ~ '^[0-9a-f]{64}$' AND ((consumed_at IS NULL AND worker_id IS NULL "
            "AND registration_id IS NULL) OR (consumed_at IS NOT NULL AND worker_id IS NOT "
            "NULL AND registration_id IS NOT NULL AND revoked_at IS NULL))",
            name="binding",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    ticket_hash: Mapped[str] = mapped_column(String(64), unique=True)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    template: Mapped[dict] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    worker_id: Mapped[UUID | None] = mapped_column(ForeignKey("judge_nodes.node_id"))
    registration_id: Mapped[UUID | None]


class JudgeNodeSession(CreatedAt, Base):
    __tablename__ = "judge_node_sessions"
    __table_args__ = (
        CheckConstraint(
            "epoch>0 AND capacity_slots BETWEEN 1 AND 64 AND heartbeat_seq>=0 AND "
            "capability_digest ~ '^[0-9a-f]{64}$' AND request_digest ~ '^[0-9a-f]{64}$'",
            name="identity",
        ),
        UniqueConstraint("node_id", "instance_id"),
    )
    node_id: Mapped[UUID] = mapped_column(ForeignKey("judge_nodes.node_id"), primary_key=True)
    epoch: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instance_id: Mapped[UUID]
    poll_id: Mapped[UUID | None]
    poll_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    registration_id: Mapped[UUID] = mapped_column(unique=True)
    request_digest: Mapped[str] = mapped_column(String(64))
    hostname: Mapped[str] = mapped_column(String(253))
    region: Mapped[str] = mapped_column(String(32))
    worker_version: Mapped[str] = mapped_column(String(64))
    capacity_slots: Mapped[int]
    capability_digest: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    registered_policy_revision: Mapped[int] = mapped_column(BigInteger)
    heartbeat_seq: Mapped[int] = mapped_column(BigInteger, server_default="0")
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telemetry: Mapped[dict | None] = mapped_column(JSONB)
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JudgeNodeAudit(CreatedAt, Base):
    __tablename__ = "judge_node_audit"
    __table_args__ = (
        Index("ix_node_audit_time", "node_id", "created_at"),
        Index(
            "uq_router_action",
            "request_id",
            unique=True,
            postgresql_where=text("action IN ('reset_circuit','strategy')"),
        ),
        Index(
            "uq_judge_policy_request",
            "request_id",
            unique=True,
            postgresql_where=text("action='policy'"),
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    actor_id: Mapped[UUID | None] = mapped_column(ForeignKey("accounts.id"))
    enrollment_id: Mapped[UUID | None] = mapped_column(ForeignKey("judge_node_enrollments.id"))
    node_id: Mapped[UUID | None] = mapped_column(ForeignKey("judge_nodes.node_id"))
    epoch: Mapped[int | None] = mapped_column(BigInteger)
    action: Mapped[str] = mapped_column(String(24))
    request_id: Mapped[UUID | None]
    details: Mapped[dict | None] = mapped_column(JSONB)


class JudgeAttempt(CreatedAt, Base):
    __tablename__ = "judge_attempts"
    __table_args__ = (
        UniqueConstraint("id", "evaluation_id"),
        UniqueConstraint("evaluation_id", "number", name="uq_judge_attempts_evaluation_number"),
        UniqueConstraint(
            "evaluation_id", "fencing_version", name="uq_judge_attempts_evaluation_fence"
        ),
        Index(
            "uq_router_request",
            "worker_id",
            "session_epoch",
            "claim_request_id",
            unique=True,
            postgresql_where=text("claim_request_id IS NOT NULL"),
        ),
        Index(
            "uq_router_slot",
            "worker_id",
            "slot_index",
            unique=True,
            postgresql_where=text(
                "slot_index IS NOT NULL AND cleanup_complete IS DISTINCT FROM true"
            ),
        ),
        CheckConstraint(
            "num_nonnulls(session_epoch,slot_index,claim_request_id,capability_digest,"
            "policy_revision,reserved_helpers,reserved_cpu_millicores,reserved_memory_bytes)=0 "
            "OR (num_nonnulls(session_epoch,slot_index,claim_request_id,capability_digest,"
            "policy_revision,reserved_helpers,reserved_cpu_millicores,reserved_memory_bytes)=8 "
            "AND node_id IS NOT NULL AND session_epoch>0 AND slot_index BETWEEN 0 AND 63 "
            "AND policy_revision>0 AND capability_digest ~ '^[0-9a-f]{64}$' "
            "AND reserved_helpers IN (1,2) AND reserved_cpu_millicores>0 "
            "AND reserved_memory_bytes>0)",
            name=conv("ck_router_reservation"),
        ),
        CheckConstraint(
            "(health_at IS NULL)=(health_event IS NULL) AND health_event IN "
            "('clean','neutral','sandbox_unavailable','cleanup_failed',"
            "'grant_unacked','acked_no_stage','renew_lost','shared')",
            name=conv("ck_health_event"),
        ),
        CheckConstraint("number BETWEEN 1 AND 5", name="number"),
        CheckConstraint("fencing_version > 0", name="fence"),
        CheckConstraint("lease_token_hash ~ '^[0-9a-f]{64}$'", name="token_digest"),
        CheckConstraint("manifest_digest ~ '^[0-9a-f]{64}$'", name="manifest_digest"),
        CheckConstraint(
            "measurement_epoch IS NULL OR measurement_epoch ~ '^[0-9a-f]{64}$'",
            name="measurement_epoch",
        ),
        CheckConstraint("sequence >= 0", name="sequence"),
        Index("ix_judge_attempts_expiry", "expires_at", "evaluation_id"),
        Index(
            "ix_route_samples",
            "worker_id",
            "route_class",
            "health_at",
            postgresql_where=text("health_event='clean' AND ack_at IS NOT NULL"),
        ),
        Index(
            "ix_route_failures",
            "health_at",
            "worker_id",
            postgresql_where=text(
                "health_event IN ('grant_unacked','acked_no_stage','renew_lost','shared')"
            ),
        ),
        Index("ix_judge_attempts_worker_claim", "worker_id", "created_at"),
        Index(
            "ix_judge_attempts_outstanding",
            "worker_id",
            postgresql_where=text("cleanup_complete IS DISTINCT FROM TRUE"),
        ),
        CheckConstraint("node_id IS NULL OR node_id = worker_id", name="node_identity"),
        Index(
            "ix_judge_attempts_node_outstanding",
            "node_id",
            postgresql_where=text("node_id IS NOT NULL AND cleanup_complete IS DISTINCT FROM TRUE"),
        ),
        Index("ix_judge_attempts_retries", "created_at", "id", postgresql_where=text("number > 1")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    evaluation_id: Mapped[UUID] = mapped_column(ForeignKey("evaluations.id"))
    worker_id: Mapped[UUID]
    node_id: Mapped[UUID | None] = mapped_column(ForeignKey("judge_nodes.node_id"))
    session_epoch: Mapped[int | None] = mapped_column(BigInteger)
    slot_index: Mapped[int | None]
    claim_request_id: Mapped[UUID | None]
    capability_digest: Mapped[str | None] = mapped_column(String(64))
    policy_revision: Mapped[int | None] = mapped_column(BigInteger)
    reserved_helpers: Mapped[int | None]
    reserved_cpu_millicores: Mapped[int | None] = mapped_column(BigInteger)
    reserved_memory_bytes: Mapped[int | None] = mapped_column(BigInteger)
    route_class: Mapped[str | None] = mapped_column(Text)
    granted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    health_event: Mapped[str | None] = mapped_column(Text)
    health_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ack_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_renew_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_stage_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    interrupted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    number: Mapped[int]
    fencing_version: Mapped[int] = mapped_column(BigInteger)
    lease_token_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    manifest: Mapped[dict] = mapped_column(JSONB)
    manifest_digest: Mapped[str] = mapped_column(String(64))
    sequence: Mapped[int] = mapped_column(BigInteger, server_default="0")
    stage: Mapped[str | None] = mapped_column(String(16))
    case_index: Mapped[int | None]
    report: Mapped[dict | None] = mapped_column(JSONB)
    report_digest: Mapped[str | None] = mapped_column(String(64))
    cleanup_complete: Mapped[bool | None] = mapped_column(Boolean)
    measurement_epoch: Mapped[str | None] = mapped_column(String(64))


class EvaluationPerformance(Base):
    """Coordinator-only immutable final projection; the platform only reads it."""

    __tablename__ = "evaluation_performance"
    __table_args__ = (
        ForeignKeyConstraint(
            ["evaluation_id", "problem_version_id"],
            ["evaluations.id", "evaluations.problem_version_id"],
        ),
        ForeignKeyConstraint(
            ["attempt_id", "evaluation_id"], ["judge_attempts.id", "judge_attempts.evaluation_id"]
        ),
        CheckConstraint("language IN ('c17','cpp20','python313','java21')", name="language"),
        CheckConstraint("comparison_group ~ '^[0-9a-f]{64}$'", name="comparison_group"),
        CheckConstraint("measurement_epoch ~ '^[0-9a-f]{64}$'", name="measurement_epoch"),
        CheckConstraint("report_digest ~ '^[0-9a-f]{64}$'", name="report_digest"),
        CheckConstraint("cpu_time_us IS NULL OR cpu_time_us >= 0", name="cpu"),
        CheckConstraint("memory_peak_bytes IS NULL OR memory_peak_bytes >= 0", name="memory"),
        Index(
            "ix_performance_group_watermark",
            "comparison_group",
            text("finished_at DESC"),
            text("evaluation_id DESC"),
        ),
        Index(
            "ix_performance_cpu_time_us_cohort",
            "comparison_group",
            text("finished_at DESC"),
            text("evaluation_id DESC"),
            postgresql_where=text("cpu_time_us IS NOT NULL"),
        ),
        Index(
            "ix_performance_memory_peak_bytes_cohort",
            "comparison_group",
            text("finished_at DESC"),
            text("evaluation_id DESC"),
            postgresql_where=text("memory_peak_bytes IS NOT NULL"),
        ),
    )

    evaluation_id: Mapped[UUID] = mapped_column(primary_key=True)
    submission_id: Mapped[UUID] = mapped_column(ForeignKey("submissions.id"))
    attempt_id: Mapped[UUID] = mapped_column(unique=True)
    problem_version_id: Mapped[UUID]
    language: Mapped[str] = mapped_column(String(16))
    comparison_group: Mapped[str] = mapped_column(String(64))
    measurement_epoch: Mapped[str] = mapped_column(String(64))
    report_digest: Mapped[str] = mapped_column(String(64))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cpu_time_us: Mapped[int | None] = mapped_column(BigInteger)
    memory_peak_bytes: Mapped[int | None] = mapped_column(BigInteger)


class CaseResult(Base):
    __tablename__ = "case_results"
    __table_args__ = (
        UniqueConstraint("attempt_id", "position"),
        ForeignKeyConstraint(
            ["case_id", "problem_version_id"], ["problem_cases.id", "problem_cases.version_id"]
        ),
        ForeignKeyConstraint(
            ["evaluation_id", "problem_version_id"],
            ["evaluations.id", "evaluations.problem_version_id"],
        ),
        ForeignKeyConstraint(
            ["attempt_id", "evaluation_id"], ["judge_attempts.id", "judge_attempts.evaluation_id"]
        ),
        CheckConstraint("position BETWEEN 0 AND 255", name="position"),
        CheckConstraint("cpu_time_us IS NULL OR cpu_time_us >= 0", name="cpu"),
        CheckConstraint("memory_peak_bytes IS NULL OR memory_peak_bytes >= 0", name="memory"),
        CheckConstraint("octet_length(checker_message) <= 256", name="checker_message_bytes"),
        CheckConstraint("partial_score_ratio BETWEEN 0 AND 1", name="partial_score_ratio"),
    )

    attempt_id: Mapped[UUID] = mapped_column(primary_key=True)
    case_id: Mapped[UUID] = mapped_column(primary_key=True)
    evaluation_id: Mapped[UUID]
    problem_version_id: Mapped[UUID]
    position: Mapped[int]
    verdict: Mapped[str] = mapped_column(String(32))
    cpu_time_us: Mapped[int | None] = mapped_column(BigInteger)
    memory_peak_bytes: Mapped[int | None] = mapped_column(BigInteger)
    checker_message: Mapped[str | None] = mapped_column(String(256))
    partial_score_ratio: Mapped[Decimal | None] = mapped_column(Numeric())


class JudgeNodeCommand(CreatedAt, Base):
    __tablename__ = "judge_node_commands"
    __table_args__ = (
        ForeignKeyConstraint(
            ["node_id", "session_epoch"],
            ["judge_node_sessions.node_id", "judge_node_sessions.epoch"],
        ),
        UniqueConstraint("node_id", "session_epoch", "command_seq"),
        CheckConstraint("command_seq>0", name=conv("judge_node_commands_command_seq_check")),
        CheckConstraint(
            "stopped_at IS NULL OR started_at IS NOT NULL", name=conv("judge_node_commands_check")
        ),
        CheckConstraint(
            "status IN ('accepted','delivered','running','succeeded','failed',"
            "'rejected','expired','unknown')",
            name=conv("judge_node_commands_status_check"),
        ),
        Index(
            "uq_exclusive_diagnostic",
            "node_id",
            unique=True,
            postgresql_where=text("started_at IS NOT NULL AND stopped_at IS NULL"),
        ),
    )
    command_id: Mapped[UUID] = mapped_column(primary_key=True)
    node_id: Mapped[UUID]
    session_epoch: Mapped[int] = mapped_column(BigInteger)
    command_seq: Mapped[int] = mapped_column(BigInteger)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    reason: Mapped[str] = mapped_column(String(200))
    command: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expected_expiry: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    diagnostic: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=FetchedValue()
    )
    stopped_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=FetchedValue()
    )
    cleanup_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=FetchedValue()
    )
