"""Pin checker units and allow dispatch to identify protected official submissions."""

import sqlalchemy as sa
from alembic import op

revision = "0127_contest_results"
down_revision = "0126_node_commands"
branch_labels = depends_on = None


def upgrade():
    # A NULL unit on an existing checker preserves its historical interpretation.
    op.add_column("problem_versions", sa.Column("checker_score_unit", sa.String(7)))
    op.create_check_constraint(
        op.f("ck_problem_versions_checker_score_unit"),
        "problem_versions",
        "checker_score_unit IS NULL OR "
        "(judge_mode <> 'standard' AND checker_score_unit IN ('ratio', 'percent'))",
    )
    op.execute("GRANT SELECT(upsolving) ON submissions TO kf_oj_outbox")
    op.execute("GRANT SELECT(key) ON rated_contests TO kf_oj_outbox")


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM problem_versions WHERE checker_score_unit IS NOT NULL) THEN
                RAISE EXCEPTION 'cannot discard pinned checker score units';
            END IF;
        END $$
    """)
    op.execute("REVOKE SELECT(key) ON rated_contests FROM kf_oj_outbox")
    op.execute("REVOKE SELECT(upsolving) ON submissions FROM kf_oj_outbox")
    op.drop_constraint(
        op.f("ck_problem_versions_checker_score_unit"), "problem_versions", type_="check"
    )
    op.drop_column("problem_versions", "checker_score_unit")
