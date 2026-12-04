"""Allow directly authored, editable official and team training publications."""

import sqlalchemy as sa
from alembic import op

revision = "0099_training_management"
down_revision = "0098_problem_file_io"

_PUBLICATIONS = "learning_training_publications"
_ITEMS = "learning_training_publication_items"
_PUBLISHED_ORDER = "ix_training_publications_scope_published"
_EDIT_COLUMNS = (
    "title, description, category, difficulty, status, published_at, updated_at, exercise_revision"
)


def upgrade():
    op.alter_column(_PUBLICATIONS, "source_plan_id", nullable=True)
    op.add_column(
        _PUBLICATIONS, sa.Column("description", sa.Text(), nullable=False, server_default="")
    )
    op.add_column(_PUBLICATIONS, sa.Column("category", sa.String(64)))
    op.add_column(_PUBLICATIONS, sa.Column("difficulty", sa.String(6)))
    op.add_column(
        _PUBLICATIONS,
        sa.Column("status", sa.String(11), nullable=False, server_default="published"),
    )
    op.create_check_constraint(
        "status", _PUBLICATIONS, "status IN ('unpublished','published','deleted')"
    )
    op.add_column(_PUBLICATIONS, sa.Column("updated_at", sa.DateTime(timezone=True)))
    op.add_column(_PUBLICATIONS, sa.Column("published_at", sa.DateTime(timezone=True)))
    op.execute(f"UPDATE {_PUBLICATIONS} SET updated_at = created_at, published_at = created_at")
    op.alter_column(_PUBLICATIONS, "updated_at", nullable=False, server_default=sa.func.now())
    op.create_index(
        _PUBLISHED_ORDER,
        _PUBLICATIONS,
        ["team_id", "published_at", "id"],
        postgresql_where=sa.text("status = 'published'"),
    )
    op.add_column(
        _PUBLICATIONS,
        sa.Column("exercise_revision", sa.Integer(), nullable=False, server_default="1"),
    )
    op.execute(f"GRANT UPDATE ({_EDIT_COLUMNS}) ON {_PUBLICATIONS} TO kf_oj_platform")
    op.execute(f"GRANT DELETE ON {_ITEMS} TO kf_oj_platform")


def downgrade():
    op.execute(f"""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM {_PUBLICATIONS}
                WHERE source_plan_id IS NULL OR status != 'published' OR exercise_revision > 1) THEN
                RAISE EXCEPTION 'cannot downgrade while managed training publications exist';
            END IF;
        END $$;
    """)
    op.execute(f"REVOKE DELETE ON {_ITEMS} FROM kf_oj_platform")
    op.execute(f"REVOKE UPDATE ({_EDIT_COLUMNS}) ON {_PUBLICATIONS} FROM kf_oj_platform")
    op.drop_index(_PUBLISHED_ORDER, table_name=_PUBLICATIONS)
    op.drop_constraint("status", _PUBLICATIONS, type_="check")
    for column in (
        "exercise_revision",
        "published_at",
        "updated_at",
        "status",
        "difficulty",
        "category",
        "description",
    ):
        op.drop_column(_PUBLICATIONS, column)
    op.alter_column(_PUBLICATIONS, "source_plan_id", nullable=False)
