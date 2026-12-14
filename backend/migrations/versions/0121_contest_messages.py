"""Contest announcements, clarifications and per-account read receipts."""

import sqlalchemy as sa
from alembic import op

revision = "0121_contest_messages"
down_revision = "0120_statement_images_budget"
branch_labels = depends_on = None


def upgrade():
    op.execute(
        "GRANT SELECT (provider_requests) ON learning_agent_model_attempts TO kf_oj_platform"
    )
    op.create_table(
        "contest_messages",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "contest_key", sa.String(80), sa.ForeignKey("scheduled_contests.key"), nullable=False
        ),
        sa.Column("version_id", sa.Uuid),
        sa.ForeignKeyConstraint(
            ["contest_key", "version_id"],
            ["contest_editor_problems.contest_key", "contest_editor_problems.version_id"],
        ),
        sa.Column("author_id", sa.Uuid, sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("team_id", sa.Uuid, sa.ForeignKey("teams.id")),
        sa.Column("moderator_id", sa.Uuid, sa.ForeignKey("accounts.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("announcement", sa.Boolean, nullable=False),
        sa.Column("pinned", sa.Boolean, nullable=False),
        sa.Column("public", sa.Boolean, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("reply", sa.Text),
    )
    op.create_index(
        "ix_contest_messages_feed",
        "contest_messages",
        ["contest_key", "pinned", "updated_at", "id"],
    )
    op.create_table(
        "contest_message_reads",
        sa.Column("account_id", sa.Uuid, sa.ForeignKey("accounts.id"), primary_key=True),
        sa.Column("message_id", sa.Uuid, sa.ForeignKey("contest_messages.id"), primary_key=True),
        sa.Column("revision", sa.Integer, nullable=False),
    )
    op.execute(
        "REVOKE ALL ON contest_messages, contest_message_reads "
        "FROM PUBLIC, kf_oj_learning_worker, kf_oj_coordinator"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON contest_messages, contest_message_reads TO kf_oj_platform"
    )


def downgrade():
    op.execute(
        "REVOKE SELECT (provider_requests) ON learning_agent_model_attempts FROM kf_oj_platform"
    )
    op.drop_table("contest_message_reads")
    op.drop_table("contest_messages")
