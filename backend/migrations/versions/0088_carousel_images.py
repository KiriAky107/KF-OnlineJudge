"""Store normalized carousel uploads by content digest."""

import sqlalchemy as sa
from alembic import op

revision = "0088_carousel_images"
down_revision = "0087_admin_contests"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "site_carousel_images",
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("data", sa.LargeBinary, nullable=False),
    )
    op.execute(
        "REVOKE ALL ON site_carousel_images FROM PUBLIC, kf_oj_learning_worker, kf_oj_coordinator"
    )
    op.execute("GRANT SELECT, INSERT ON site_carousel_images TO kf_oj_platform")


def downgrade():
    op.drop_table("site_carousel_images")
