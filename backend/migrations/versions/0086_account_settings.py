"""Private profile preference and one normalized avatar per account."""

import sqlalchemy as sa
from alembic import op

revision = "0086_account_settings"
down_revision = "0085_account_roles"


def upgrade():
    op.add_column(
        "accounts", sa.Column("profile_private", sa.Boolean, nullable=False, server_default="false")
    )
    op.add_column("accounts", sa.Column("avatar_id", sa.Uuid, unique=True))
    op.add_column("accounts", sa.Column("avatar_data", sa.LargeBinary))
    op.create_check_constraint("avatar", "accounts", "(avatar_id IS NULL) = (avatar_data IS NULL)")
    op.execute(
        "GRANT UPDATE(profile_private, avatar_id, avatar_data, password_hash) "
        "ON accounts TO kf_oj_platform"
    )


def downgrade():
    op.drop_constraint("avatar", "accounts", type_="check")
    op.drop_column("accounts", "avatar_data")
    op.drop_column("accounts", "avatar_id")
    op.drop_column("accounts", "profile_private")
    op.execute("REVOKE UPDATE(password_hash) ON accounts FROM kf_oj_platform")
