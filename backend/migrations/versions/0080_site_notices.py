"""Persist administrator-published site notices."""

import sqlalchemy as sa
from alembic import op

revision = "0080_site_notices"
down_revision = "0079_boundary_evidence"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "site_notices",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("body", sa.String(4000), nullable=False),
        sa.Column("visible", sa.Boolean, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.execute("REVOKE ALL ON site_notices FROM PUBLIC, kf_oj_learning_worker, kf_oj_coordinator")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE (title, category, body, visible) ON site_notices "
        "TO kf_oj_platform"
    )


def downgrade():
    op.drop_table("site_notices")
