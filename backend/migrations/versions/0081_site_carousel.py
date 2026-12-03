"""Homepage slides, including the two editable starter illustrations."""

from uuid import UUID

import sqlalchemy as sa
from alembic import op

revision = "0081_site_carousel"
down_revision = "0080_site_notices"
branch_labels = None
depends_on = None


def upgrade():
    slides = op.create_table(
        "site_carousel",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("title", sa.String(80), nullable=False),
        sa.Column("image_url", sa.String(2048), nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("visible", sa.Boolean, nullable=False),
    )
    op.bulk_insert(
        slides,
        [
            dict(
                id=UUID("b0f378c2-4924-42bc-831f-6ab49b13c4dc"),
                title="练习中心",
                image_url="/images/home-banner.svg",
                position=10,
                visible=True,
            ),
            dict(
                id=UUID("cc550e49-9656-4481-9de3-182eda96933d"),
                title="算法星图",
                image_url="/images/algorithm-atlas.svg",
                position=20,
                visible=True,
            ),
        ],
    )
    op.execute("REVOKE ALL ON site_carousel FROM PUBLIC, kf_oj_learning_worker, kf_oj_coordinator")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE (title, image_url, position, visible) ON site_carousel "
        "TO kf_oj_platform"
    )


def downgrade():
    op.drop_table("site_carousel")
