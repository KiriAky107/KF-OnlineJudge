"""Immutable published versions, ordered cases, and mutable public availability."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from kf_oj.infra.db.base import Base
from kf_oj.infra.db.columns import CreatedAt


class StatementImage(CreatedAt, Base):
    __tablename__ = "statement_images"

    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    author_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    data: Mapped[bytes]


class Problem(CreatedAt, Base):
    __tablename__ = "problems"
    __table_args__ = (
        CheckConstraint("slug ~ '^[a-z0-9][a-z0-9_-]{0,63}$'", name="slug"),
        ForeignKeyConstraint(
            ["active_version_id", "id"],
            ["problem_versions.id", "problem_versions.problem_id"],
            name="fk_problems_active_version",
            use_alter=True,
            deferrable=True,
            initially="DEFERRED",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    active_version_id: Mapped[UUID | None]
    visibility: Mapped[str] = mapped_column(String(12), server_default="public")
    enabled: Mapped[bool] = mapped_column(Boolean, server_default="true")


class ProblemVersion(CreatedAt, Base):
    __tablename__ = "problem_versions"
    __table_args__ = (
        UniqueConstraint("id", "problem_id"),
        UniqueConstraint("problem_id", "revision"),
        CheckConstraint("revision > 0", name="revision"),
        CheckConstraint("octet_length(statement) BETWEEN 1 AND 262144", name="statement_bytes"),
        CheckConstraint("char_length(title) BETWEEN 1 AND 160", name="title_size"),
        CheckConstraint("comparison = 'exact_bytes'", name="comparison"),
        CheckConstraint("job_wall_time_us BETWEEN 1000 AND 3600000000", name="job_wall"),
        CheckConstraint("judging_schema_version IN (1,2)", name="judging_schema"),
        CheckConstraint(
            "checker_artifact_state = 'ready' AND ("
            "(judge_mode = 'standard' AND checker_language IS NULL "
            "AND checker_artifact_digest IS NULL AND checker_toolchain IS NULL) OR "
            "(judge_mode IN ('spj', 'interactive') AND judging_schema_version = 2 "
            "AND checker_language IS NOT NULL AND checker_language = 'cpp20' "
            'AND checker_artifact_digest IS NOT NULL AND checker_artifact_digest COLLATE "C" '
            "~ '^[0-9a-f]{64}$' AND checker_toolchain IS NOT NULL "
            "AND jsonb_typeof(checker_toolchain) = 'object' "
            "AND (judge_mode <> 'interactive' OR io_mode = 'stdio')))",
            name="checker_configuration",
        ),
        CheckConstraint(
            "checker_score_unit IS NULL OR "
            "(judge_mode <> 'standard' AND checker_score_unit IN ('ratio', 'percent'))",
            name="checker_score_unit",
        ),
        CheckConstraint(
            "checker_time_limit_ms BETWEEN 500 AND 20000 "
            "AND checker_memory_limit_mb BETWEEN 64 AND 1024",
            name="checker_limits",
        ),
        CheckConstraint(
            "judge_case_mode IN ('all', 'fail_fast') "
            "AND jsonb_typeof(user_extra_files) = 'object' "
            "AND jsonb_typeof(judge_extra_files) = 'object' "
            "AND jsonb_typeof(code_templates) = 'object' "
            "AND (judging_schema_version = 2 OR (judge_case_mode = 'all' "
            "AND user_extra_files = '{}' AND judge_extra_files = '{}'))",
            name="interactive_extras",
        ),
        ForeignKeyConstraint(
            ["checker_artifact_digest", "checker_artifact_state"],
            ["artifacts.digest", "artifacts.state"],
            name="fk_problem_versions_checker_artifact",
        ),
        Index(
            "ix_problem_versions_checker_artifact",
            "checker_artifact_digest",
            postgresql_where=text("checker_artifact_digest IS NOT NULL"),
        ),
        CheckConstraint(
            "(io_mode = 'stdio' AND input_file IS NULL AND output_file IS NULL) OR "
            "(io_mode = 'file' AND judging_schema_version = 2 "
            "AND input_file IS NOT NULL AND output_file IS NOT NULL "
            'AND lower(input_file COLLATE "C") <> lower(output_file COLLATE "C"))',
            name="io_configuration",
        ),
        *(
            CheckConstraint(
                f"{field} COLLATE \"C\" ~ '^[A-Za-z0-9._-]{{1,64}}$' AND "
                f'{field} COLLATE "C" !~* \'(^[.]$|[.][.]|^main$|^a[.]out$|'
                "[.](c|cc|cpp|cxx|h|hpp|py|pyc|java|class|exe|o|obj|jar)$)'",
                name=field,
            )
            for field in ("input_file", "output_file")
        ),
        CheckConstraint(
            "oi_case_points IS NULL OR (array_ndims(oi_case_points) = 1 "
            "AND cardinality(oi_case_points) BETWEEN 1 AND 256 "
            "AND array_lower(oi_case_points, 1) = 1 "
            "AND array_position(oi_case_points, NULL) IS NULL "
            "AND 1 <= ALL(oi_case_points) AND 10000 >= ALL(oi_case_points))",
            name="oi_case_points",
        ),
        CheckConstraint(
            "(judging_schema_version = 1 AND language_configurations IS NULL "
            "AND toolchain IS NOT NULL AND compile_limits IS NOT NULL "
            "AND run_limits IS NOT NULL AND job_wall_time_us IS NOT NULL) OR "
            "(judging_schema_version = 2 AND language_configurations IS NOT NULL "
            "AND toolchain IS NULL AND compile_limits IS NULL "
            "AND run_limits IS NULL AND job_wall_time_us IS NULL "
            "AND public.kf_valid_language_configurations(languages, language_configurations))",
            name="language_configurations",
        ),
        Index("ix_problem_versions_public", "problem_id", "published_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    problem_id: Mapped[UUID] = mapped_column(ForeignKey("problems.id"))
    revision: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(160))
    statement: Mapped[str] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(String(160))
    languages: Mapped[list[str]] = mapped_column(JSONB)
    judging_schema_version: Mapped[int] = mapped_column(SmallInteger, server_default="1")
    judge_case_mode: Mapped[str] = mapped_column(String(16), server_default="all")
    user_extra_files: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    judge_extra_files: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    code_templates: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    judge_mode: Mapped[str] = mapped_column(String(16), server_default="standard")
    checker_language: Mapped[str | None] = mapped_column(String(16))
    checker_score_unit: Mapped[str | None] = mapped_column(String(7))
    checker_artifact_digest: Mapped[str | None] = mapped_column(String(64))
    checker_artifact_state: Mapped[str] = mapped_column(String(8), server_default="ready")
    checker_toolchain: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    checker_time_limit_ms: Mapped[int] = mapped_column(Integer, server_default="5000")
    checker_memory_limit_mb: Mapped[int] = mapped_column(Integer, server_default="256")
    io_mode: Mapped[str] = mapped_column(String(5), server_default="stdio")
    input_file: Mapped[str | None] = mapped_column(String(64))
    output_file: Mapped[str | None] = mapped_column(String(64))
    language_configurations: Mapped[list[dict] | None] = mapped_column(JSONB(none_as_null=True))
    toolchain: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    compile_limits: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    run_limits: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    job_wall_time_us: Mapped[int | None] = mapped_column(BigInteger)
    comparison: Mapped[str] = mapped_column(String(16), server_default="exact_bytes")
    oi_case_points: Mapped[list[int] | None] = mapped_column(ARRAY(Integer))
    public_samples: Mapped[list[dict]] = mapped_column(JSONB)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProblemCase(Base):
    __tablename__ = "problem_cases"
    __table_args__ = (
        UniqueConstraint("id", "version_id"),
        UniqueConstraint("version_id", "position"),
        CheckConstraint("position BETWEEN 0 AND 255", name="position"),
        ForeignKeyConstraint(
            ["input_digest", "artifact_state"], ["artifacts.digest", "artifacts.state"]
        ),
        ForeignKeyConstraint(
            ["expected_digest", "artifact_state"],
            ["artifacts.digest", "artifacts.state"],
            name="fk_problem_cases_expected_digest_artifacts",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    version_id: Mapped[UUID] = mapped_column(ForeignKey("problem_versions.id"))
    position: Mapped[int]
    input_digest: Mapped[str] = mapped_column(String(64))
    expected_digest: Mapped[str] = mapped_column(String(64))
    input_name: Mapped[str | None] = mapped_column(String(128))
    output_name: Mapped[str | None] = mapped_column(String(128))
    artifact_state: Mapped[str] = mapped_column(String(8), Computed("'ready'", persisted=True))
