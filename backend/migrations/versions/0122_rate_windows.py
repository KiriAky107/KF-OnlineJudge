"""Keep sliding request budgets across API processes and Redis outages."""

from alembic import op

revision = "0122_rate_windows"
down_revision = "0121_contest_messages"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE request_rate_hits (
            bucket bytea NOT NULL,
            expires_at timestamptz NOT NULL
        )
    """)
    op.create_index("ix_rate_bucket", "request_rate_hits", ["bucket", "expires_at"])
    op.create_index("ix_rate_expiration", "request_rate_hits", ["expires_at"])
    op.execute(
        "REVOKE ALL ON request_rate_hits FROM PUBLIC, kf_oj_learning_worker, kf_oj_coordinator"
    )
    op.execute("GRANT SELECT, INSERT, DELETE ON request_rate_hits TO kf_oj_platform")


def downgrade():
    op.drop_table("request_rate_hits")
