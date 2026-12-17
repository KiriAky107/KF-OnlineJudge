"""Separate owned self-tests sharing only execution and outbox machinery."""

import sqlalchemy as sa
from alembic import op

revision = "0011_self_tests"
down_revision = "0010_learning_plans"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "self_tests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("problem_id", sa.Uuid(), nullable=False),
        sa.Column("problem_version_id", sa.Uuid(), nullable=False),
        sa.Column("language", sa.String(16), nullable=False),
        sa.Column("source_digest", sa.String(64), nullable=False),
        sa.Column("stdin_digest", sa.String(64), nullable=False),
        sa.Column("stdin_bytes", sa.BigInteger(), nullable=False),
        sa.Column(
            "empty_digest",
            sa.String(64),
            sa.Computed(
                "'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'",
                persisted=True,
            ),
            nullable=False,
        ),
        sa.Column(
            "artifact_state", sa.String(8), sa.Computed("'ready'", persisted=True), nullable=False
        ),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_self_tests"),
        sa.UniqueConstraint("account_id", "idempotency_key", name="uq_self_tests_idempotency"),
        sa.UniqueConstraint("id", "problem_version_id", name="uq_self_tests_version"),
        sa.ForeignKeyConstraint(
            ["problem_version_id", "problem_id"],
            ["problem_versions.id", "problem_versions.problem_id"],
            name="fk_self_tests_problem_version_id_problem_versions",
        ),
        sa.ForeignKeyConstraint(
            ["source_digest", "artifact_state"],
            ["artifacts.digest", "artifacts.state"],
            name="fk_self_tests_source",
        ),
        sa.ForeignKeyConstraint(
            ["stdin_digest", "artifact_state"],
            ["artifacts.digest", "artifacts.state"],
            name="fk_self_tests_stdin",
        ),
        sa.ForeignKeyConstraint(
            ["empty_digest", "artifact_state"],
            ["artifacts.digest", "artifacts.state"],
            name="fk_self_tests_empty",
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name="fk_self_tests_account_id_accounts",
        ),
        sa.CheckConstraint("stdin_bytes BETWEEN 0 AND 65536", name="ck_self_tests_stdin_bytes"),
    )
    op.alter_column("evaluations", "submission_id", nullable=True)
    op.add_column("evaluations", sa.Column("self_test_id", sa.Uuid(), nullable=True))
    op.create_unique_constraint("uq_evaluations_self_test_id", "evaluations", ["self_test_id"])
    op.create_foreign_key(
        "fk_evaluations_self_test",
        "evaluations",
        "self_tests",
        ["self_test_id", "problem_version_id"],
        ["id", "problem_version_id"],
    )
    op.create_check_constraint(
        "execution_owner", "evaluations", "(submission_id IS NULL) <> (self_test_id IS NULL)"
    )
    op.execute("GRANT SELECT,INSERT ON self_tests TO kf_oj_platform")
    op.execute("GRANT SELECT ON self_tests TO kf_oj_coordinator")
    op.execute("GRANT INSERT(self_test_id) ON evaluations TO kf_oj_platform")


def downgrade():
    op.drop_constraint(op.f("ck_evaluations_execution_owner"), "evaluations")
    op.drop_constraint("fk_evaluations_self_test", "evaluations")
    op.drop_constraint("uq_evaluations_self_test_id", "evaluations")
    op.drop_column("evaluations", "self_test_id")
    op.alter_column("evaluations", "submission_id", nullable=False)
    op.drop_table("self_tests")
