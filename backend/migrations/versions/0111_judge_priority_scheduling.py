"""Persist judge priority, fairness counters and retry audit markers."""

import sqlalchemy as sa
from alembic import op

revision = "0111_judge_priority_scheduling"
down_revision = "0110_judge_nodes_cluster"
branch_labels = None
depends_on = None


def upgrade():
    timestamp = sa.DateTime(timezone=True)
    op.add_column("scheduled_contests", sa.Column("judge_node_group", sa.String(32)))
    op.add_column(
        "evaluations", sa.Column("priority", sa.SmallInteger(), server_default="4", nullable=False)
    )
    op.add_column("evaluations", sa.Column("dead_lettered_at", timestamp))
    op.add_column("judge_attempts", sa.Column("retry_scheduled_at", timestamp))
    op.execute("""UPDATE evaluations SET priority=CASE
        WHEN self_test_id IS NOT NULL THEN 10
        WHEN rejudge_operation_id IS NOT NULL THEN 1
        WHEN EXISTS (SELECT 1 FROM submissions s WHERE s.id=submission_id
                     AND s.contest_key IS NOT NULL AND NOT s.upsolving) THEN 7
        ELSE 4 END
        WHERE self_test_id IS NOT NULL OR rejudge_operation_id IS NOT NULL
           OR EXISTS (SELECT 1 FROM submissions s WHERE s.id=submission_id
                      AND s.contest_key IS NOT NULL AND NOT s.upsolving)""")
    op.create_check_constraint(
        op.f("ck_evaluations_priority"), "evaluations", "priority IN (1,4,7,10)"
    )
    op.create_index(
        "ix_evaluations_dispatch",
        "evaluations",
        [sa.text("priority DESC"), "not_before", "created_at", "id"],
        postgresql_where=sa.text("state='queued'"),
    )
    op.create_index(
        "ix_evaluations_dead_letters",
        "evaluations",
        ["dead_lettered_at"],
        postgresql_where=sa.text("dead_lettered_at IS NOT NULL"),
    )
    op.create_index("ix_judge_attempts_created_at", "judge_attempts", ["created_at"])
    op.create_index(
        "ix_judge_attempts_retry_scheduled",
        "judge_attempts",
        ["retry_scheduled_at"],
        postgresql_where=sa.text("retry_scheduled_at IS NOT NULL"),
    )
    op.create_table(
        "judge_dispatch_lanes",
        sa.Column("priority", sa.SmallInteger(), primary_key=True),
        sa.Column("skipped", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("skipped BETWEEN 0 AND 8", name="bounded_skips"),
    )
    op.execute("INSERT INTO judge_dispatch_lanes(priority) VALUES (10),(7),(4),(1)")
    op.execute("GRANT UPDATE(judge_node_group) ON scheduled_contests TO kf_oj_platform")
    op.execute(
        "GRANT SELECT(starts_at,ends_at,judge_node_group) ON scheduled_contests "
        "TO kf_oj_coordinator"
    )
    op.execute("GRANT INSERT(priority) ON evaluations TO kf_oj_platform")
    op.execute("GRANT UPDATE(dead_lettered_at) ON evaluations TO kf_oj_coordinator")
    op.execute("GRANT UPDATE(retry_scheduled_at) ON judge_attempts TO kf_oj_coordinator")
    op.execute("GRANT UPDATE(lock_owner,locked_until) ON outbox TO kf_oj_coordinator")
    op.execute("GRANT SELECT ON judge_dispatch_lanes TO kf_oj_coordinator")
    op.execute("GRANT UPDATE(skipped) ON judge_dispatch_lanes TO kf_oj_coordinator")


def downgrade():
    op.drop_table("judge_dispatch_lanes")
    op.execute("REVOKE UPDATE(lock_owner,locked_until) ON outbox FROM kf_oj_coordinator")
    op.drop_index("ix_judge_attempts_retry_scheduled", table_name="judge_attempts")
    op.drop_index("ix_judge_attempts_created_at", table_name="judge_attempts")
    op.drop_index("ix_evaluations_dead_letters", table_name="evaluations")
    op.drop_index("ix_evaluations_dispatch", table_name="evaluations")
    op.drop_constraint(op.f("ck_evaluations_priority"), "evaluations", type_="check")
    op.drop_column("judge_attempts", "retry_scheduled_at")
    op.drop_column("evaluations", "dead_lettered_at")
    op.drop_column("evaluations", "priority")
    op.execute("REVOKE SELECT(starts_at,ends_at) ON scheduled_contests FROM kf_oj_coordinator")
    op.drop_column("scheduled_contests", "judge_node_group")
