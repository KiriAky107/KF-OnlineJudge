"""Preserve problem sources and administrator test filenames on immutable versions."""

import sqlalchemy as sa
from alembic import op

revision = "0097_problem_authoring"
down_revision = "0096_contest_captcha"


def upgrade():
    op.add_column("problem_versions", sa.Column("source", sa.String(160)))
    op.add_column("problem_cases", sa.Column("input_name", sa.String(128)))
    op.add_column("problem_cases", sa.Column("output_name", sa.String(128)))


def downgrade():
    op.drop_column("problem_cases", "output_name")
    op.drop_column("problem_cases", "input_name")
    op.drop_column("problem_versions", "source")
