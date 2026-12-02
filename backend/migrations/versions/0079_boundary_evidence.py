"""Keep per-case resource observations private and separate from learning receipts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0079_boundary_evidence"
down_revision = "0078_comment_threads_likes"
branch_labels = depends_on = None

_TABLE = "learning_diagnostic_boundary_evidence"


def upgrade():
    op.create_table(
        _TABLE,
        sa.Column("owner_id", sa.Uuid, primary_key=True),
        sa.Column("request_id", sa.Uuid, primary_key=True),
        sa.Column("evidence", postgresql.JSONB, nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id", "request_id"],
            ["learning_diagnostic_requests.owner_id", "learning_diagnostic_requests.id"],
            ondelete="CASCADE",
        ),
    )
    op.execute(f"GRANT INSERT ON {_TABLE} TO kf_oj_platform")


def downgrade():
    op.drop_table(_TABLE)
