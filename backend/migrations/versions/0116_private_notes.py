"""Require explicit consent to publish personal notes."""

import sqlalchemy as sa
from alembic import op

revision = "0116_private_notes"
down_revision = "0115_training_profile_visibility"
branch_labels = depends_on = None


def upgrade() -> None:
    op.alter_column("accounts", "public_notes", server_default=sa.false())
    # 0115 did not distinguish an explicit opt-in from its public default.
    op.execute("UPDATE accounts SET public_notes = FALSE WHERE public_notes")


def downgrade() -> None:
    op.alter_column("accounts", "public_notes", server_default=sa.true())
