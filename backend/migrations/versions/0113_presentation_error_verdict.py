"""Permit presentation errors in optimization diagnostic observations."""

from alembic import op

revision = "0113_presentation_error_verdict"
down_revision = "0112_public_cache_notifications"
branch_labels = depends_on = None

_TABLE = "learning_diagnostic_requests"
_CONSTRAINT = f"ck_{_TABLE}_outcome"
_OUTCOME = (
    "((mode = 'optimization' AND ubsan IS NULL AND batch_outcome IS NULL "
    "AND (state = 'observed') = (o2 IS NOT NULL) "
    "AND (o2 IS NOT NULL AND o2 IN ({contrast})) = (o0 IS NOT NULL)) "
    "OR (mode = 'ubsan' AND o2 IS NULL AND o0 IS NULL AND batch_outcome IS NULL "
    "AND (state = 'observed') = (ubsan IS NOT NULL) "
    "AND (ubsan IS NULL OR jsonb_typeof(ubsan) = 'object')) "
    "OR (mode = 'batch' AND o2 IS NULL AND o0 IS NULL AND ubsan IS NULL "
    "AND (state = 'observed') = (batch_outcome IS NOT NULL) "
    "AND (batch_outcome IS NULL OR batch_outcome IN "
    "('input_not_verified', 'runtime_error', 'resource_limit') "
    "OR (batch_purpose = 'boundary' AND batch_outcome = 'completed') "
    "OR (batch_purpose = 'differential' AND batch_outcome IN "
    "('reference_pending', 'reduction_verified', 'reduction_unverified', "
    "'accepted', 'compilation_error', 'wrong_answer'))))) "
    "AND (state = 'failed') = (failure_code IS NOT NULL)"
)
_PREVIOUS = "'wrong_answer', 'runtime_error'"


def _replace(contrast: str) -> None:
    op.drop_constraint(op.f(_CONSTRAINT), _TABLE, type_="check")
    op.create_check_constraint(op.f(_CONSTRAINT), _TABLE, _OUTCOME.format(contrast=contrast))


def upgrade() -> None:
    _replace(f"{_PREVIOUS}, 'presentation_error'")


def downgrade() -> None:
    _replace(_PREVIOUS)
