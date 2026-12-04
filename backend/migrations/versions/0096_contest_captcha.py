"""Store expiring contest registration challenges and allow self-cancellation."""

import sqlalchemy as sa
from alembic import op

revision = "0096_contest_captcha"
down_revision = "0095_contest_registration"

TABLE = "contest_registration_captchas"


def upgrade():
    op.create_table(
        TABLE,
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("accounts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "contest_key",
            sa.String(80),
            sa.ForeignKey("scheduled_contests.key", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("captcha_id", sa.Uuid(), nullable=False),
        sa.Column("code_digest", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(op.f("ix_contest_registration_captchas_expires_at"), TABLE, ["expires_at"])
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO kf_oj_platform")
    op.execute("GRANT DELETE ON contest_entrants TO kf_oj_platform")


def downgrade():
    op.execute("REVOKE DELETE ON contest_entrants FROM kf_oj_platform")
    op.drop_table(TABLE)
