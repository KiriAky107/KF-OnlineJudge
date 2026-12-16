"""Separate statement uploads and index outstanding model budget leases."""

import sqlalchemy as sa
from alembic import op

revision = "0120_statement_images_budget"
down_revision = "0119_judging_correctness"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "statement_images",
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("author_id", sa.Uuid, sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("data", sa.LargeBinary, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.execute(
        "REVOKE ALL ON statement_images FROM PUBLIC, kf_oj_learning_worker, kf_oj_coordinator"
    )
    op.execute("GRANT SELECT, INSERT ON statement_images TO kf_oj_platform")
    op.create_index(
        "ix_agent_model_budget_active",
        "learning_agent_model_attempts",
        ["expires_at", "owner_id"],
        postgresql_where=sa.text("finished_at IS NULL"),
        if_not_exists=True,
    )


def downgrade():
    op.drop_index(
        "ix_agent_model_budget_active",
        table_name="learning_agent_model_attempts",
        if_exists=True,
    )
    op.drop_table("statement_images")
