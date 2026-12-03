"""Add account signatures, scoped email codes, and a live registration override."""

import sqlalchemy as sa
from alembic import op

revision = "0091_account_enhancements"
down_revision = "0090_discussion_tags_images"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("accounts", sa.Column("signature", sa.String(160)))
    op.execute("GRANT UPDATE (email, signature) ON accounts TO kf_oj_platform")
    op.add_column(
        "registration_codes",
        sa.Column("scope", sa.String(48), nullable=False, server_default="register"),
    )
    op.create_table(
        "identity_registration_settings",
        sa.Column("id", sa.SmallInteger, primary_key=True, autoincrement=False),
        sa.Column("enabled", sa.Boolean),
        sa.CheckConstraint("id = 1", name="singleton"),
    )
    op.execute("INSERT INTO identity_registration_settings (id) VALUES (1)")
    op.execute("GRANT SELECT, UPDATE (enabled) ON identity_registration_settings TO kf_oj_platform")


def downgrade():
    op.drop_table("identity_registration_settings")
    op.execute("DELETE FROM registration_codes WHERE scope <> 'register'")
    op.drop_column("registration_codes", "scope")
    op.execute("REVOKE UPDATE (email, signature) ON accounts FROM kf_oj_platform")
    op.drop_column("accounts", "signature")
