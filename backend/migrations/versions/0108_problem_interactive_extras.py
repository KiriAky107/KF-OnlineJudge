"""Store immutable judging strategy, sandbox files and public code templates."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0108_problem_interactive_extras"
down_revision = "0107_problem_spj_interactive"
branch_labels = depends_on = None

_TABLE = "problem_versions"
_MAPS = ("user_extra_files", "judge_extra_files", "code_templates")


def upgrade() -> None:
    op.add_column(
        _TABLE, sa.Column("judge_case_mode", sa.String(16), nullable=False, server_default="all")
    )
    for name in _MAPS:
        op.add_column(
            _TABLE, sa.Column(name, JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb"))
        )
    op.create_check_constraint(
        op.f("ck_problem_versions_interactive_extras"),
        _TABLE,
        "judge_case_mode IN ('all', 'fail_fast') "
        "AND jsonb_typeof(user_extra_files) = 'object' "
        "AND jsonb_typeof(judge_extra_files) = 'object' "
        "AND jsonb_typeof(code_templates) = 'object' "
        "AND (judging_schema_version = 2 OR (judge_case_mode = 'all' "
        "AND user_extra_files = '{}' AND judge_extra_files = '{}'))",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_problem_versions_interactive_extras"), _TABLE, type_="check")
    for name in (*_MAPS, "judge_case_mode"):
        op.drop_column(_TABLE, name)
