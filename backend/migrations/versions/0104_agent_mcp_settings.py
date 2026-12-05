"""Persist learning Agent and MCP settings."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0104_agent_mcp_settings"
down_revision = "0103_learning_mcp_reads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_settings",
        sa.Column("id", sa.SmallInteger, primary_key=True, autoincrement=False),
        sa.Column("policy", JSONB, nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_agent_settings_singleton")),
    )
    op.execute("INSERT INTO agent_settings (id, policy) VALUES (1, '{}')")
    op.execute("GRANT SELECT, UPDATE ON agent_settings TO kf_oj_platform")
    op.execute("GRANT SELECT ON agent_settings TO kf_oj_learning_worker")
    op.create_table(
        "agent_mcp_servers",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("name", sa.String(96), nullable=False),
        sa.Column("transport", sa.String(16), nullable=False),
        sa.Column("endpoint", sa.String(512), nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("allowed_tools", JSONB, nullable=False),
        sa.Column("timeout_seconds", sa.Integer, nullable=False),
        sa.Column("bearer_token_ciphertext", sa.LargeBinary),
        sa.CheckConstraint(
            "transport IN ('streamable_http', 'sse')", name=op.f("ck_agent_mcp_servers_transport")
        ),
        sa.CheckConstraint(
            "timeout_seconds BETWEEN 1 AND 60", name=op.f("ck_agent_mcp_servers_timeout")
        ),
    )
    op.execute("REVOKE ALL ON agent_mcp_servers FROM PUBLIC, kf_oj_learning_worker")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON agent_mcp_servers TO kf_oj_platform")


def downgrade() -> None:
    op.drop_table("agent_mcp_servers")
    op.drop_table("agent_settings")
