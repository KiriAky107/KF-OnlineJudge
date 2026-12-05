"""Persist ACM team participation, submissions and rating history."""

import sqlalchemy as sa
from alembic import op

revision = "0101_team_contests"
down_revision = "0100_system_settings"


def upgrade():
    op.add_column(
        "scheduled_contests",
        sa.Column("participation_mode", sa.String(10), nullable=False, server_default="individual"),
    )
    op.add_column(
        "scheduled_contests",
        sa.Column("max_team_size", sa.Integer, nullable=False, server_default="3"),
    )
    op.create_check_constraint(
        "participation_mode", "scheduled_contests", "participation_mode IN ('individual', 'team')"
    )
    op.create_check_constraint(
        "max_team_size", "scheduled_contests", "max_team_size BETWEEN 2 AND 5"
    )
    op.create_check_constraint(
        "team_requires_acm",
        "scheduled_contests",
        "participation_mode <> 'team' OR "
        "(format = 'acm' AND registration_mode <> 'contest_accounts_only')",
    )
    op.execute(
        "GRANT UPDATE (participation_mode, max_team_size) ON scheduled_contests TO kf_oj_platform"
    )
    op.add_column(
        "teams", sa.Column("team_rating", sa.Integer, nullable=False, server_default="1500")
    )
    op.execute("GRANT UPDATE (team_rating) ON teams TO kf_oj_platform")
    op.create_table(
        "contest_team_registrations",
        sa.Column(
            "contest_key", sa.String(80), sa.ForeignKey("scheduled_contests.key"), primary_key=True
        ),
        sa.Column("team_id", sa.Uuid, sa.ForeignKey("teams.id"), primary_key=True),
        sa.Column(
            "registered_by_account_id", sa.Uuid, sa.ForeignKey("accounts.id"), nullable=False
        ),
    )
    op.create_index(
        "ix_contest_team_registrations_team",
        "contest_team_registrations",
        ["team_id", "contest_key"],
    )
    op.execute("GRANT SELECT, INSERT, DELETE ON contest_team_registrations TO kf_oj_platform")
    op.add_column("contest_entrants", sa.Column("team_id", sa.Uuid))
    op.create_foreign_key(
        "fk_contest_entrants_team_registration",
        "contest_entrants",
        "contest_team_registrations",
        ["contest_key", "team_id"],
        ["contest_key", "team_id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_contest_entrants_team",
        "contest_entrants",
        ["contest_key", "team_id"],
        postgresql_where=sa.text("team_id IS NOT NULL"),
    )
    op.add_column("submissions", sa.Column("team_id", sa.Uuid))
    op.create_foreign_key(
        "fk_submissions_team_id_teams", "submissions", "teams", ["team_id"], ["id"]
    )
    op.add_column(
        "rated_contests", sa.Column("teams", sa.Integer, nullable=False, server_default="0")
    )
    op.create_table(
        "contest_team_rating_changes",
        sa.Column(
            "contest_key", sa.String(80), sa.ForeignKey("rated_contests.key"), primary_key=True
        ),
        sa.Column("team_id", sa.Uuid, sa.ForeignKey("teams.id"), primary_key=True),
        sa.Column("rank", sa.Integer, nullable=False),
        sa.Column("solved", sa.Integer, nullable=False),
        sa.Column("old_rating", sa.Integer, nullable=False),
        sa.Column("new_rating", sa.Integer, nullable=False),
    )
    op.create_index(
        "ix_contest_team_rating_changes_team_id", "contest_team_rating_changes", ["team_id"]
    )
    op.execute("GRANT SELECT, INSERT ON contest_team_rating_changes TO kf_oj_platform")


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM scheduled_contests WHERE participation_mode = 'team') THEN
                RAISE EXCEPTION 'cannot downgrade while team contests exist';
            END IF;
        END $$
    """)
    op.drop_table("contest_team_rating_changes")
    op.drop_column("rated_contests", "teams")
    op.drop_column("submissions", "team_id")
    op.drop_column("contest_entrants", "team_id")
    op.drop_table("contest_team_registrations")
    op.drop_column("teams", "team_rating")
    for constraint in ("team_requires_acm", "max_team_size", "participation_mode"):
        op.drop_constraint(constraint, "scheduled_contests", type_="check")
    op.drop_column("scheduled_contests", "max_team_size")
    op.drop_column("scheduled_contests", "participation_mode")
