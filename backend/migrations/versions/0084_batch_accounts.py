"""Keep the shared initial password encrypted and private to the platform."""

import sqlalchemy as sa
from alembic import op

revision = "0084_batch_accounts"
down_revision = "0083_registration_email"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "identity_batch_settings",
        sa.Column("id", sa.SmallInteger, primary_key=True, autoincrement=False),
        sa.Column("password_ciphertext", sa.LargeBinary),
        sa.CheckConstraint("id = 1", name="singleton"),
    )
    op.execute("INSERT INTO identity_batch_settings (id) VALUES (1)")
    op.execute(
        "GRANT SELECT, UPDATE (password_ciphertext) ON identity_batch_settings TO kf_oj_platform"
    )


def downgrade():
    op.drop_table("identity_batch_settings")
