"""Keep the authorized contest on new self-tests."""

import sqlalchemy as sa
from alembic import op

revision = "0117_contest_self_tests"
down_revision = "0116_private_notes"
branch_labels = depends_on = None


def upgrade() -> None:
    op.add_column(
        "self_tests",
        sa.Column("contest_key", sa.String(80), sa.ForeignKey("scheduled_contests.key")),
    )


def downgrade() -> None:
    op.drop_column("self_tests", "contest_key")
