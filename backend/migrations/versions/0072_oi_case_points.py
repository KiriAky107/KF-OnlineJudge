"""Store optional immutable OI case weights on published problem versions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0072_oi_case_points"
down_revision = "0071_luogu_difficulty_levels"
branch_labels = depends_on = None

_VALID_POINTS = (
    "oi_case_points IS NULL OR (array_ndims(oi_case_points) = 1 "
    "AND cardinality(oi_case_points) BETWEEN 1 AND 256 "
    "AND array_lower(oi_case_points, 1) = 1 "
    "AND array_position(oi_case_points, NULL) IS NULL "
    "AND 1 <= ALL(oi_case_points) AND 10000 >= ALL(oi_case_points))"
)


def upgrade():
    op.add_column("problem_versions", sa.Column("oi_case_points", ARRAY(sa.Integer)))
    op.create_check_constraint("oi_case_points", "problem_versions", _VALID_POINTS)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM problem_versions WHERE oi_case_points IS NOT NULL)
            THEN RAISE EXCEPTION 'published OI case scores must be retained'; END IF;
        END $$;
    """)
    op.drop_constraint("oi_case_points", "problem_versions", type_="check")
    op.drop_column("problem_versions", "oi_case_points")
