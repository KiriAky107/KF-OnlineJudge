"""Store account notifications and category-scoped unread state."""

import sqlalchemy as sa
from alembic import op

revision = "0092_account_notifications"
down_revision = "0091_account_enhancements"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "account_notifications",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "recipient_id",
            sa.Uuid,
            sa.ForeignKey("accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("category", sa.String(7), nullable=False),
        sa.Column("actor_name", sa.String(24)),
        sa.Column("post_id", sa.Uuid, sa.ForeignKey("community_posts.id", ondelete="CASCADE")),
        sa.Column("title", sa.String(120)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "category IN ('comment', 'reply', 'like', 'system', 'message')", name="category"
        ),
    )
    op.create_index(
        "ix_account_notifications_page",
        "account_notifications",
        ["recipient_id", "category", "created_at", "id"],
    )
    op.create_index(
        "ix_account_notifications_unread",
        "account_notifications",
        ["recipient_id", "category"],
        postgresql_where=sa.text("read_at IS NULL"),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE (read_at) ON account_notifications TO kf_oj_platform")


def downgrade():
    op.drop_table("account_notifications")
