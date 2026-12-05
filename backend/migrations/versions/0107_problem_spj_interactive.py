"""Bind immutable special judge configuration and record checker results."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0107_problem_spj_interactive"
down_revision = "0106_learning_chat_context"
branch_labels = depends_on = None

_VERSION = "problem_versions"
_RESULT = "case_results"
_CHECK = """checker_artifact_state = 'ready' AND ((
    judge_mode = 'standard' AND checker_language IS NULL
    AND checker_artifact_digest IS NULL AND checker_toolchain IS NULL
) OR (
    judge_mode IN ('spj', 'interactive') AND judging_schema_version = 2
    AND checker_language IS NOT NULL AND checker_language = 'cpp20'
    AND checker_artifact_digest IS NOT NULL
    AND checker_artifact_digest COLLATE "C" ~ '^[0-9a-f]{64}$'
    AND checker_toolchain IS NOT NULL AND jsonb_typeof(checker_toolchain) = 'object'
    AND (judge_mode <> 'interactive' OR io_mode = 'stdio')
))"""


def upgrade() -> None:
    op.add_column(
        _VERSION, sa.Column("judge_mode", sa.String(16), nullable=False, server_default="standard")
    )
    op.add_column(_VERSION, sa.Column("checker_language", sa.String(16)))
    op.add_column(_VERSION, sa.Column("checker_artifact_digest", sa.String(64)))
    op.add_column(_VERSION, sa.Column("checker_toolchain", JSONB()))
    op.add_column(
        _VERSION,
        sa.Column("checker_time_limit_ms", sa.Integer(), nullable=False, server_default="5000"),
    )
    op.add_column(
        _VERSION,
        sa.Column("checker_memory_limit_mb", sa.Integer(), nullable=False, server_default="256"),
    )
    op.add_column(
        _VERSION,
        # BEFORE UPDATE compares the old and new rows before generated columns are filled.
        sa.Column("checker_artifact_state", sa.String(8), nullable=False, server_default="ready"),
    )
    op.create_check_constraint(op.f("ck_problem_versions_checker_configuration"), _VERSION, _CHECK)
    op.create_check_constraint(
        op.f("ck_problem_versions_checker_limits"),
        _VERSION,
        "checker_time_limit_ms BETWEEN 500 AND 20000 "
        "AND checker_memory_limit_mb BETWEEN 64 AND 1024",
    )
    op.create_foreign_key(
        "fk_problem_versions_checker_artifact",
        _VERSION,
        "artifacts",
        ["checker_artifact_digest", "checker_artifact_state"],
        ["digest", "state"],
    )
    op.create_index(
        "ix_problem_versions_checker_artifact",
        _VERSION,
        ["checker_artifact_digest"],
        postgresql_where=sa.text("checker_artifact_digest IS NOT NULL"),
    )
    op.add_column(_RESULT, sa.Column("checker_message", sa.String(256)))
    op.add_column(_RESULT, sa.Column("partial_score_ratio", sa.Numeric(5, 4)))
    op.create_check_constraint(
        op.f("ck_case_results_checker_message_bytes"),
        _RESULT,
        "octet_length(checker_message) <= 256",
    )
    op.create_check_constraint(
        op.f("ck_case_results_partial_score_ratio"), _RESULT, "partial_score_ratio BETWEEN 0 AND 1"
    )
    op.execute("GRANT SELECT (key, format) ON scheduled_contests TO kf_oj_coordinator")


def downgrade() -> None:
    op.execute("REVOKE SELECT (key, format) ON scheduled_contests FROM kf_oj_coordinator")
    for name in ("checker_message_bytes", "partial_score_ratio"):
        op.drop_constraint(op.f(f"ck_case_results_{name}"), _RESULT, type_="check")
    op.drop_column(_RESULT, "partial_score_ratio")
    op.drop_column(_RESULT, "checker_message")
    op.drop_index("ix_problem_versions_checker_artifact", table_name=_VERSION)
    op.drop_constraint("fk_problem_versions_checker_artifact", _VERSION, type_="foreignkey")
    for name in ("checker_configuration", "checker_limits"):
        op.drop_constraint(op.f(f"ck_problem_versions_{name}"), _VERSION, type_="check")
    for name in (
        "checker_artifact_state",
        "checker_memory_limit_mb",
        "checker_time_limit_ms",
        "checker_toolchain",
        "checker_artifact_digest",
        "checker_language",
        "judge_mode",
    ):
        op.drop_column(_VERSION, name)
