"""Separate editable display names from canonical login names."""

import sqlalchemy as sa
from alembic import op

revision = "0082_account_nickname"
down_revision = "0081_site_carousel"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("accounts", sa.Column("nickname", sa.String(40)))
    op.execute("GRANT INSERT (nickname), UPDATE (nickname) ON accounts TO kf_oj_platform")


def downgrade():
    op.drop_column("accounts", "nickname")
