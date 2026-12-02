"""Keep replies in their original floor and record each account's comment likes."""

import sqlalchemy as sa
from alembic import op

revision = "0078_comment_threads_likes"
down_revision = "0077_judge_observation_indexes"
branch_labels = depends_on = None


def upgrade():
    for name in ("root_id", "reply_to_id"):
        op.add_column(
            "community_comments", sa.Column(name, sa.Uuid, sa.ForeignKey("community_comments.id"))
        )
    op.create_index(
        "ix_community_comments_floor",
        "community_comments",
        ["post_id", "root_id", "created_at", "id"],
    )
    op.create_table(
        "community_comment_likes",
        sa.Column("comment_id", sa.Uuid, sa.ForeignKey("community_comments.id"), primary_key=True),
        sa.Column("account_id", sa.Uuid, sa.ForeignKey("accounts.id"), primary_key=True),
    )
    op.execute(
        "REVOKE ALL ON community_comment_likes FROM PUBLIC, "
        "kf_oj_learning_worker, kf_oj_coordinator"
    )
    op.execute("GRANT SELECT, INSERT, DELETE ON community_comment_likes TO kf_oj_platform")


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM community_comments WHERE root_id IS NOT NULL)
                    OR EXISTS (SELECT 1 FROM community_comment_likes) THEN
                RAISE EXCEPTION 'cannot downgrade while threaded replies or likes exist';
            END IF;
        END $$;
    """)
    op.drop_table("community_comment_likes")
    op.drop_index("ix_community_comments_floor", table_name="community_comments")
    op.drop_column("community_comments", "reply_to_id")
    op.drop_column("community_comments", "root_id")
