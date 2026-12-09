"""Share personal trainings and control profile section visibility."""

import sqlalchemy as sa
from alembic import op

revision = "0115_training_profile_visibility"
down_revision = "0114_self_test_transcripts"
branch_labels = depends_on = None


def upgrade() -> None:
    for name in ("public_notes", "public_submissions", "public_achievements"):
        op.add_column(
            "accounts", sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.true())
        )
    op.add_column(
        "learning_plans",
        sa.Column("is_public", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "learning_plans",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute("UPDATE learning_plans SET updated_at = created_at")
    op.alter_column("learning_plans", "updated_at", nullable=False, server_default=sa.func.now())
    op.create_index(
        "ix_learning_plans_public_created",
        "learning_plans",
        [sa.text("created_at DESC"), "id"],
        postgresql_where=sa.text("is_public"),
    )
    op.execute(
        "GRANT UPDATE(public_notes, public_submissions, public_achievements) "
        "ON accounts TO kf_oj_platform"
    )
    op.execute("GRANT UPDATE(is_public, updated_at) ON learning_plans TO kf_oj_platform")


def downgrade() -> None:
    op.drop_index("ix_learning_plans_public_created", table_name="learning_plans")
    op.drop_column("learning_plans", "updated_at")
    op.drop_column("learning_plans", "is_public")
    for name in ("public_achievements", "public_submissions", "public_notes"):
        op.drop_column("accounts", name)
