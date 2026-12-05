"""Persist the active problem and submission for a learning conversation."""

import sqlalchemy as sa
from alembic import op

revision = "0106_learning_chat_context"
down_revision = "0105_rejudge_jobs"
branch_labels = depends_on = None

_TABLE = "learning_agent_sessions"


def upgrade() -> None:
    # Revision 0012 uses the current ORM table when initializing a fresh database.
    op.add_column(_TABLE, sa.Column("active_problem_version_id", sa.Uuid()), if_not_exists=True)
    op.add_column(_TABLE, sa.Column("active_submission_id", sa.Uuid()), if_not_exists=True)
    op.execute(
        f"GRANT UPDATE (active_problem_version_id, active_submission_id) "
        f"ON {_TABLE} TO kf_oj_learning_worker"
    )
    op.execute(
        "GRANT SELECT (session_id, root_session_id) ON learning_agent_conversation_sessions "
        "TO kf_oj_learning_worker"
    )


def downgrade() -> None:
    op.execute(
        "REVOKE SELECT (session_id, root_session_id) ON learning_agent_conversation_sessions "
        "FROM kf_oj_learning_worker"
    )
    op.drop_column(_TABLE, "active_submission_id")
    op.drop_column(_TABLE, "active_problem_version_id")
