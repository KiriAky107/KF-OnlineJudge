"""Register managed judge nodes and record interrupted leases."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0110_judge_nodes_cluster"
down_revision = "0109_public_cache_revisions"
branch_labels = None
depends_on = None


def upgrade():
    timestamp = sa.DateTime(timezone=True)
    op.create_table(
        "judge_nodes",
        sa.Column("node_id", sa.Uuid(), primary_key=True),
        sa.Column("display_name", sa.String(80), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="offline"),
        sa.Column("drain_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("max_concurrency", sa.Integer(), nullable=False),
        sa.Column("active_jobs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cpu_usage_pct", sa.Float(), nullable=True),
        sa.Column("memory_used_mb", sa.BigInteger(), nullable=True),
        sa.Column("memory_total_mb", sa.BigInteger(), nullable=True),
        sa.Column("supported_languages", JSONB(), nullable=False, server_default="[]"),
        sa.Column("supports_spj", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("supports_interactive", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("capabilities", JSONB(), nullable=False, server_default="{}"),
        sa.Column("last_heartbeat_at", timestamp, nullable=True),
        sa.Column("version", sa.String(64), nullable=True),
        sa.Column("created_at", timestamp, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", timestamp, nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", timestamp, nullable=True),
        sa.CheckConstraint(
            "status IN ('online','draining','offline','disabled')",
            name=op.f("ck_judge_nodes_status"),
        ),
        sa.CheckConstraint(
            "token_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_judge_nodes_token_digest")
        ),
        sa.CheckConstraint(
            "max_concurrency BETWEEN 1 AND 64 AND active_jobs BETWEEN 0 AND max_concurrency",
            name=op.f("ck_judge_nodes_slots"),
        ),
    )
    op.add_column("judge_attempts", sa.Column("node_id", sa.Uuid(), nullable=True))
    op.add_column("judge_attempts", sa.Column("interrupted_at", timestamp, nullable=True))
    op.create_foreign_key(
        "fk_judge_attempts_node_id_judge_nodes",
        "judge_attempts",
        "judge_nodes",
        ["node_id"],
        ["node_id"],
    )
    op.create_check_constraint(
        op.f("ck_judge_attempts_node_identity"),
        "judge_attempts",
        "node_id IS NULL OR node_id = worker_id",
    )
    op.create_index(
        "ix_judge_attempts_node_outstanding",
        "judge_attempts",
        ["node_id"],
        postgresql_where=sa.text("node_id IS NOT NULL AND cleanup_complete IS DISTINCT FROM TRUE"),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON judge_nodes TO kf_oj_platform")
    op.execute("GRANT SELECT ON judge_nodes TO kf_oj_coordinator")
    op.execute("GRANT UPDATE(status,active_jobs,updated_at) ON judge_nodes TO kf_oj_coordinator")
    op.execute("GRANT UPDATE(interrupted_at) ON judge_attempts TO kf_oj_coordinator")


def downgrade():
    op.drop_index("ix_judge_attempts_node_outstanding", table_name="judge_attempts")
    op.drop_constraint(op.f("ck_judge_attempts_node_identity"), "judge_attempts", type_="check")
    op.drop_constraint(
        "fk_judge_attempts_node_id_judge_nodes", "judge_attempts", type_="foreignkey"
    )
    op.drop_column("judge_attempts", "interrupted_at")
    op.drop_column("judge_attempts", "node_id")
    op.drop_table("judge_nodes")
