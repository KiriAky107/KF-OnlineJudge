"""Persist contest settings and distinguish official submissions from upsolving."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0094_contest_system"
down_revision = "0093_carousel_subtitle"


def upgrade():
    op.drop_constraint("format", "scheduled_contests", type_="check")
    op.alter_column("scheduled_contests", "contest_format", new_column_name="format")
    op.execute("UPDATE scheduled_contests SET format = lower(format)")
    op.alter_column("scheduled_contests", "format", server_default="acm")
    op.create_check_constraint("format", "scheduled_contests", "format IN ('acm','oi')")
    for column in (
        sa.Column("is_rated", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("oi_scoring_mode", sa.String(4), nullable=False, server_default="best"),
        sa.Column("freeze_minutes", sa.Integer, nullable=False, server_default="0"),
        sa.Column("unfrozen_at", sa.DateTime(timezone=True)),
        sa.Column("public_standings", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("allow_upsolving", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("allowed_ip_cidrs", ARRAY(sa.Text), nullable=False, server_default="{}"),
    ):
        op.add_column("scheduled_contests", column)
    op.execute(
        "UPDATE scheduled_contests SET is_rated = true "
        "WHERE key IN (SELECT key FROM rated_contests)"
    )
    op.create_check_constraint(
        "oi_scoring_mode", "scheduled_contests", "oi_scoring_mode IN ('best','last')"
    )
    op.create_check_constraint("freeze_minutes", "scheduled_contests", "freeze_minutes >= 0")
    op.execute(
        "GRANT UPDATE (format, is_rated, oi_scoring_mode, freeze_minutes, unfrozen_at, "
        "public_standings, allow_upsolving, allowed_ip_cidrs) ON scheduled_contests "
        "TO kf_oj_platform"
    )
    op.add_column("submissions", sa.Column("contest_key", sa.String(80)))
    op.add_column(
        "submissions", sa.Column("upsolving", sa.Boolean, nullable=False, server_default=sa.false())
    )
    op.create_foreign_key(
        "fk_submissions_contest_problem",
        "submissions",
        "contest_editor_problems",
        ["contest_key", "problem_version_id"],
        ["contest_key", "version_id"],
    )
    op.create_check_constraint(
        "upsolving_contest", "submissions", "NOT upsolving OR contest_key IS NOT NULL"
    )
    op.create_index(
        "ix_submissions_contest_history",
        "submissions",
        ["contest_key", "created_at", "id"],
        postgresql_where=sa.text("contest_key IS NOT NULL"),
    )
    op.create_index("ix_contest_entrants_contest", "contest_entrants", ["contest_key"])


def downgrade():
    op.drop_index("ix_contest_entrants_contest", table_name="contest_entrants")
    op.drop_index("ix_submissions_contest_history", table_name="submissions")
    op.drop_constraint("upsolving_contest", "submissions", type_="check")
    op.drop_constraint("fk_submissions_contest_problem", "submissions", type_="foreignkey")
    op.drop_column("submissions", "upsolving")
    op.drop_column("submissions", "contest_key")
    op.drop_constraint("freeze_minutes", "scheduled_contests", type_="check")
    op.drop_constraint("oi_scoring_mode", "scheduled_contests", type_="check")
    op.drop_constraint("format", "scheduled_contests", type_="check")
    op.execute("REVOKE UPDATE (format) ON scheduled_contests FROM kf_oj_platform")
    for name in (
        "is_rated",
        "oi_scoring_mode",
        "freeze_minutes",
        "unfrozen_at",
        "public_standings",
        "allow_upsolving",
        "allowed_ip_cidrs",
    ):
        op.drop_column("scheduled_contests", name)
    op.execute("UPDATE scheduled_contests SET format = upper(format)")
    op.alter_column(
        "scheduled_contests", "format", new_column_name="contest_format", server_default="ACM"
    )
    op.create_check_constraint("format", "scheduled_contests", "contest_format IN ('ACM','OI')")
