"""Store bounded communication records for interactive self-tests."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0114_self_test_transcripts"
down_revision = "0113_presentation_error_verdict"
branch_labels = depends_on = None


def upgrade() -> None:
    # Revision 0011 creates the table from ORM metadata on fresh databases.
    op.add_column(
        "self_tests",
        sa.Column("interaction_transcript", JSONB(), nullable=True),
        if_not_exists=True,
    )
    op.add_column(
        "self_tests",
        sa.Column("transcript_truncated", sa.Boolean(), server_default=sa.false(), nullable=False),
        if_not_exists=True,
    )
    op.execute(
        "GRANT UPDATE(interaction_transcript, transcript_truncated) ON self_tests "
        "TO kf_oj_coordinator"
    )


def downgrade() -> None:
    op.drop_column("self_tests", "transcript_truncated")
    op.drop_column("self_tests", "interaction_transcript")
