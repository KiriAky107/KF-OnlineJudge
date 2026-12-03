"""Support site-wide discussion tags, unbound posts and normalized image uploads."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0090_discussion_tags_images"
down_revision = "0089_reset_default_password"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("community_posts", "problem_version_id", nullable=True)
    op.create_check_constraint(
        op.f("ck_community_posts_solution_problem"),
        "community_posts",
        "kind <> 'solution' OR problem_version_id IS NOT NULL",
    )
    for table in ("community_posts", "community_post_revisions"):
        op.add_column(table, sa.Column("tags", ARRAY(sa.String(32))))
    op.execute("""
        UPDATE community_posts
        SET tags = ARRAY[CASE WHEN kind = 'solution' THEN 'solution' ELSE 'chat' END]
    """)
    op.execute("""
        UPDATE community_post_revisions AS revisions SET tags = posts.tags
        FROM community_posts AS posts WHERE revisions.entry_id = posts.id
    """)
    for table in ("community_posts", "community_post_revisions"):
        op.alter_column(table, "tags", nullable=False)
    op.create_index("ix_community_posts_tags", "community_posts", ["tags"], postgresql_using="gin")
    op.execute("GRANT UPDATE (tags) ON community_posts TO kf_oj_platform")

    op.create_table(
        "community_images",
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("author_id", sa.Uuid, sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("data", sa.LargeBinary, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_community_images_author", "community_images", ["author_id", "created_at"])
    op.execute(
        "REVOKE ALL ON community_images FROM PUBLIC, kf_oj_learning_worker, kf_oj_coordinator"
    )
    op.execute("GRANT SELECT, INSERT ON community_images TO kf_oj_platform")


def downgrade():
    op.alter_column("community_posts", "problem_version_id", nullable=False)
    op.drop_constraint(
        op.f("ck_community_posts_solution_problem"), "community_posts", type_="check"
    )
    op.drop_index("ix_community_posts_tags", table_name="community_posts")
    op.drop_column("community_posts", "tags")
    op.drop_column("community_post_revisions", "tags")
    op.drop_table("community_images")
