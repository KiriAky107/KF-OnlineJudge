"""Store published problem discussions, replies, and their earlier text."""

import sqlalchemy as sa
from alembic import op

revision = "0076_problem_discussions"
down_revision = "0075_submission_rejudging"
branch_labels = depends_on = None


def _contribution_columns(body_limit):
    return (
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("author_id", sa.Uuid, sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("author_name", sa.String(24), nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("hidden_by", sa.Uuid, sa.ForeignKey("accounts.id")),
        sa.Column("hidden_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(f"char_length(body) BETWEEN 1 AND {body_limit}", name="body"),
        sa.CheckConstraint("revision >= 1", name="revision"),
        sa.CheckConstraint("(hidden_at IS NULL) = (hidden_by IS NULL)", name="moderation"),
    )


def _previous_text(parent):
    return (
        sa.Column("entry_id", sa.Uuid, sa.ForeignKey(f"{parent}.id"), primary_key=True),
        sa.Column("revision", sa.Integer, primary_key=True),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def upgrade():
    op.create_table(
        "community_posts",
        *_contribution_columns(10000),
        sa.Column(
            "problem_version_id", sa.Uuid, sa.ForeignKey("problem_versions.id"), nullable=False
        ),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.CheckConstraint("kind IN ('discussion', 'solution')", name="kind"),
        sa.CheckConstraint("char_length(title) BETWEEN 1 AND 120", name="title"),
    )
    op.create_index("ix_community_posts_page", "community_posts", ["created_at", "id"])
    op.create_index(
        "ix_community_posts_problem", "community_posts", ["problem_version_id", "created_at", "id"]
    )
    op.create_index("ix_community_posts_author", "community_posts", ["author_id", "created_at"])
    op.create_table(
        "community_comments",
        *_contribution_columns(2000),
        sa.Column("post_id", sa.Uuid, sa.ForeignKey("community_posts.id"), nullable=False),
    )
    op.create_index(
        "ix_community_comments_post", "community_comments", ["post_id", "created_at", "id"]
    )
    op.create_index(
        "ix_community_comments_author", "community_comments", ["author_id", "created_at"]
    )
    op.create_table(
        "community_post_revisions",
        *_previous_text("community_posts"),
        sa.Column("title", sa.String(120), nullable=False),
    )
    op.create_table("community_comment_revisions", *_previous_text("community_comments"))
    tables = (
        "community_posts, community_comments, community_post_revisions, community_comment_revisions"
    )
    op.execute(f"REVOKE ALL ON {tables} FROM PUBLIC, kf_oj_learning_worker, kf_oj_coordinator")
    op.execute(f"GRANT SELECT, INSERT ON {tables} TO kf_oj_platform")
    op.execute(
        "GRANT UPDATE (title, body, revision, updated_at, hidden_by, hidden_at) "
        "ON community_posts TO kf_oj_platform"
    )
    op.execute(
        "GRANT UPDATE (body, revision, updated_at, hidden_by, hidden_at) "
        "ON community_comments TO kf_oj_platform"
    )


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM community_posts) THEN
                RAISE EXCEPTION 'cannot downgrade while discussions exist';
            END IF;
        END $$;
    """)
    for table in (
        "community_comment_revisions",
        "community_post_revisions",
        "community_comments",
        "community_posts",
    ):
        op.drop_table(table)
