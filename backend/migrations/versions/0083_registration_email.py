"""Add private registration mail settings and expiring verification codes."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0083_registration_email"
down_revision = "0082_account_nickname"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("accounts", sa.Column("email", sa.String(254), nullable=True))
    op.create_unique_constraint("uq_accounts_email", "accounts", ["email"])
    op.execute("GRANT INSERT (email) ON accounts TO kf_oj_platform")
    op.create_table(
        "identity_mail_settings",
        sa.Column("id", sa.SmallInteger, primary_key=True, autoincrement=False),
        sa.Column("configuration", JSONB, nullable=False),
        sa.Column("password_ciphertext", sa.LargeBinary),
        sa.CheckConstraint("id = 1", name="singleton"),
    )
    op.execute("INSERT INTO identity_mail_settings (id, configuration) VALUES (1, '{}')")
    op.execute("GRANT SELECT, UPDATE ON identity_mail_settings TO kf_oj_platform")
    op.create_table(
        "registration_codes",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("email", sa.String(254), nullable=False, index=True),
        sa.Column("peer_hash", sa.String(64), nullable=False, index=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("digest", sa.LargeBinary),
        sa.Column("attempts_left", sa.SmallInteger, nullable=False),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON registration_codes TO kf_oj_platform")


def downgrade():
    op.drop_table("registration_codes")
    op.drop_table("identity_mail_settings")
    op.drop_column("accounts", "email")
