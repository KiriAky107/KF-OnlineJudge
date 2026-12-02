"""Bound recent retry and configured-node observation queries on growing judge history."""

import sqlalchemy as sa
from alembic import op

revision = "0077_judge_observation_indexes"
down_revision = "0076_problem_discussions"
branch_labels = depends_on = None


def upgrade():
    op.create_index("ix_judge_attempts_worker_claim", "judge_attempts", ["worker_id", "created_at"])
    op.create_index(
        "ix_judge_attempts_outstanding",
        "judge_attempts",
        ["worker_id"],
        postgresql_where=sa.text("cleanup_complete IS DISTINCT FROM TRUE"),
    )
    op.create_index(
        "ix_judge_attempts_retries",
        "judge_attempts",
        ["created_at", "id"],
        postgresql_where=sa.text("number > 1"),
    )


def downgrade():
    for index in (
        "ix_judge_attempts_retries",
        "ix_judge_attempts_outstanding",
        "ix_judge_attempts_worker_claim",
    ):
        op.drop_index(index, table_name="judge_attempts")
