"""Keep old evaluation results when an administrator queues a rejudge."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0075_submission_rejudging"
down_revision = "0074_merge_trial_history"


def upgrade():
    op.add_column(
        "evaluations",
        sa.Column("is_current", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.add_column("evaluations", sa.Column("rejudge_operation_id", postgresql.UUID()))
    op.add_column("evaluations", sa.Column("rejudge_actor_id", postgresql.UUID()))
    op.create_foreign_key(
        "fk_evaluations_rejudge_actor", "evaluations", "accounts", ["rejudge_actor_id"], ["id"]
    )
    op.create_check_constraint(
        op.f("ck_evaluations_rejudge_binding"),
        "evaluations",
        "(rejudge_operation_id IS NULL) = (rejudge_actor_id IS NULL) "
        "AND (rejudge_operation_id IS NULL OR submission_id IS NOT NULL) "
        "AND (submission_id IS NOT NULL OR is_current)",
    )
    op.drop_constraint("uq_evaluations_submission_id", "evaluations", type_="unique")
    op.create_index(
        "uq_evaluations_current_submission",
        "evaluations",
        ["submission_id"],
        unique=True,
        postgresql_where=sa.text("submission_id IS NOT NULL AND is_current"),
    )
    op.create_index(
        "uq_evaluations_original_submission",
        "evaluations",
        ["submission_id"],
        unique=True,
        postgresql_where=sa.text("submission_id IS NOT NULL AND rejudge_operation_id IS NULL"),
    )
    op.create_unique_constraint(
        "uq_evaluations_rejudge_operation", "evaluations", ["submission_id", "rejudge_operation_id"]
    )
    op.execute(
        "GRANT INSERT(rejudge_operation_id,rejudge_actor_id), UPDATE(is_current) "
        "ON evaluations TO kf_oj_platform"
    )
    op.execute("GRANT SELECT(rejudge_operation_id) ON evaluations TO kf_oj_learning_worker")


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM evaluations WHERE rejudge_operation_id IS NOT NULL) THEN
                RAISE EXCEPTION 'Cannot downgrade with retained rejudge history';
            END IF;
        END $$;
    """)
    op.drop_constraint("uq_evaluations_rejudge_operation", "evaluations", type_="unique")
    op.drop_index("uq_evaluations_original_submission", table_name="evaluations")
    op.drop_index("uq_evaluations_current_submission", table_name="evaluations")
    op.create_unique_constraint("uq_evaluations_submission_id", "evaluations", ["submission_id"])
    op.drop_constraint(op.f("ck_evaluations_rejudge_binding"), "evaluations", type_="check")
    op.drop_constraint("fk_evaluations_rejudge_actor", "evaluations", type_="foreignkey")
    op.drop_column("evaluations", "rejudge_actor_id")
    op.drop_column("evaluations", "rejudge_operation_id")
    op.drop_column("evaluations", "is_current")
