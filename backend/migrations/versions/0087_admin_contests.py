"""Problem audience, contest format and configurable participation restrictions."""

import sqlalchemy as sa
from alembic import op

revision = "0087_admin_contests"
down_revision = "0086_account_settings"


# These worker-side SQL projections also consume public problem content.
def restrict_projections(before, after):
    for signature in (
        "kf_learning_review_problem(uuid)",
        "kf_learning_prerequisite_evidence(uuid,text[],timestamptz)",
        "kf_review_batch_receipts(uuid,bigint,text[])",
    ):
        definition = op.get_bind().scalar(
            sa.text("SELECT pg_get_functiondef(CAST(:signature AS regprocedure))"),
            {"signature": "public." + signature},
        )
        op.execute(definition.replace(before, after))


def upgrade():
    op.add_column(
        "problems",
        sa.Column("visibility", sa.String(12), nullable=False, server_default="public"),
        if_not_exists=True,
    )
    op.create_check_constraint(
        "visibility", "problems", "visibility IN ('public','hidden','contest_only')"
    )
    op.execute("GRANT UPDATE(visibility) ON problems TO kf_oj_platform")
    op.execute("GRANT SELECT(visibility) ON problems TO kf_oj_learning_worker")
    restrict_projections("p.enabled", "(p.enabled AND p.visibility = 'public')")
    op.add_column(
        "scheduled_contests",
        sa.Column("contest_format", sa.String(3), nullable=False, server_default="ACM"),
        if_not_exists=True,
    )
    op.create_check_constraint("format", "scheduled_contests", "contest_format IN ('ACM','OI')")
    for name in ("agent_disabled", "discussion_disabled"):
        op.add_column(
            "scheduled_contests",
            sa.Column(name, sa.Boolean, nullable=False, server_default="true"),
            if_not_exists=True,
        )
    op.execute("GRANT SELECT(agent_disabled) ON scheduled_contests TO kf_oj_learning_worker")
    op.execute(
        "GRANT UPDATE(agent_disabled,discussion_disabled) ON scheduled_contests TO kf_oj_platform"
    )


def downgrade():
    restrict_projections("(p.enabled AND p.visibility = 'public')", "p.enabled")
    op.drop_column("problems", "visibility")
    for name in ("agent_disabled", "discussion_disabled", "contest_format"):
        op.drop_column("scheduled_contests", name)
