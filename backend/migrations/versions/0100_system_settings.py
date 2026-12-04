"""Store administrator-managed site and learning model settings."""

import sqlalchemy as sa
from alembic import op

revision = "0100_system_settings"
down_revision = "0099_training_management"


def upgrade():
    op.add_column(
        "identity_registration_settings",
        sa.Column("site_name", sa.String(64), nullable=False, server_default="KF OnlineJudge"),
    )
    op.execute("GRANT UPDATE (site_name) ON identity_registration_settings TO kf_oj_platform")
    op.create_table(
        "learning_assistant_api_settings",
        sa.Column("id", sa.SmallInteger, primary_key=True, autoincrement=False),
        sa.Column("enabled", sa.Boolean, nullable=True),
        sa.Column("api_type", sa.String(24), nullable=False),
        sa.Column("base_url", sa.String(512), nullable=False),
        sa.Column("model", sa.String(96), nullable=False),
        sa.Column("temperature", sa.Float),
        sa.Column("max_tokens", sa.Integer, nullable=False),
        sa.Column("timeout_seconds", sa.Integer, nullable=False),
        sa.Column("api_key_ciphertext", sa.LargeBinary),
        sa.CheckConstraint("id = 1", name="singleton"),
    )
    op.execute("""
        INSERT INTO learning_assistant_api_settings
            (id, api_type, base_url, model, temperature, max_tokens, timeout_seconds)
        VALUES (1, 'openai_compatible', '', '', NULL, 2048, 30)
    """)
    op.execute("GRANT SELECT, UPDATE ON learning_assistant_api_settings TO kf_oj_platform")
    op.execute("GRANT SELECT ON learning_assistant_api_settings TO kf_oj_learning_worker")


def downgrade():
    op.drop_table("learning_assistant_api_settings")
    op.drop_column("identity_registration_settings", "site_name")
