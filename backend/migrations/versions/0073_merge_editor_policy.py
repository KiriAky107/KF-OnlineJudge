"""Join the deployed contest editor and current platform migration histories."""

revision = "0073_merge_editor_policy"
down_revision = ("0052_contest_editor_policy", "0072_oi_case_points")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
