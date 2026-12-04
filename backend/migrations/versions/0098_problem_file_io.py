"""Store the IO configuration on each immutable problem version."""

import sqlalchemy as sa
from alembic import op

revision = "0098_problem_file_io"
down_revision = "0097_problem_authoring"


def upgrade():
    op.add_column(
        "problem_versions",
        sa.Column("io_mode", sa.String(5), nullable=False, server_default="stdio"),
    )
    op.add_column("problem_versions", sa.Column("input_file", sa.String(64)))
    op.add_column("problem_versions", sa.Column("output_file", sa.String(64)))
    op.create_check_constraint(
        "io_configuration",
        "problem_versions",
        "(io_mode = 'stdio' AND input_file IS NULL AND output_file IS NULL) OR "
        "(io_mode = 'file' AND judging_schema_version = 2 "
        "AND input_file IS NOT NULL AND output_file IS NOT NULL "
        'AND lower(input_file COLLATE "C") <> lower(output_file COLLATE "C"))',
    )
    for field in ("input_file", "output_file"):
        op.create_check_constraint(
            field,
            "problem_versions",
            f"{field} COLLATE \"C\" ~ '^[A-Za-z0-9._-]{{1,64}}$' AND "
            f'{field} COLLATE "C" !~* \'(^[.]$|[.][.]|^main$|^a[.]out$|'
            "[.](c|cc|cpp|cxx|h|hpp|py|pyc|java|class|exe|o|obj|jar)$)'",
        )


def downgrade():
    for field in ("input_file", "output_file"):
        op.drop_constraint(field, "problem_versions", type_="check")
    op.drop_constraint("io_configuration", "problem_versions", type_="check")
    op.drop_column("problem_versions", "output_file")
    op.drop_column("problem_versions", "input_file")
    op.drop_column("problem_versions", "io_mode")
