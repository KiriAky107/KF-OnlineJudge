"""Expand the default problem difficulty ladder while retaining assigned keys."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import insert

revision = "0071_luogu_difficulty_levels"
down_revision = "0070_review_batch_receipt_ids"
branch_labels = depends_on = None

_LEVELS = sa.table(
    "problem_difficulty_levels",
    sa.column("key", sa.String),
    sa.column("label", sa.String),
    sa.column("score", sa.Integer),
    sa.column("color", sa.String),
    sa.column("tier", sa.String),
)
_DEFAULTS = (
    ("easy", ("简单", 800, "#19be6b"), ("入门", 800, "#e74c3c")),
    ("medium", ("中等", 1400, "#2d8cf0"), ("普及", 1400, "#d8a718")),
    ("hard", ("困难", 2000, "#ed3f14"), ("提高", 2000, "#0796a5")),
)
_ADDITIONAL = (
    ("luogu_popular_minus", "普及−", 1100, "#ed7b20", "easy"),
    ("luogu_popular_plus", "普及+/提高−", 1700, "#299367", "medium"),
    ("luogu_advanced_plus", "提高+/省选−", 2300, "#347bc4", "hard"),
    ("luogu_provincial", "省选/NOI−", 2700, "#8653bb", "hard"),
    ("luogu_noi", "NOI/NOI+/CTS", 3200, "#525867", "hard"),
)


def _update_level(key, before, after):
    columns = ("label", "score", "color")
    op.execute(
        _LEVELS.update()
        .where(
            _LEVELS.c.key == key,
            *(_LEVELS.c[name] == value for name, value in zip(columns, before, strict=True)),
        )
        .values(dict(zip(columns, after, strict=True)))
    )


def upgrade():
    for key, before, after in _DEFAULTS:
        _update_level(key, before, after)
    op.execute(
        insert(_LEVELS)
        .values(
            [
                dict(zip(("key", "label", "score", "color", "tier"), row, strict=True))
                for row in _ADDITIONAL
            ]
        )
        .on_conflict_do_nothing(index_elements=[_LEVELS.c.key])
    )


def downgrade():
    for key, before, after in _DEFAULTS:
        _update_level(key, after, before)
    # Older application versions already support arbitrary difficulty keys.
    # Keep the added levels so a downgrade retains assignments and local edits.
