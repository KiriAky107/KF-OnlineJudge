"""Store public site branding and its two replaceable images."""

import sqlalchemy as sa
from alembic import op

revision = "0102_site_branding"
down_revision = "0101_team_contests"

SETTINGS_TABLE = "identity_registration_settings"
IMAGES_TABLE = "identity_site_brand_images"


def upgrade():
    columns = (
        sa.Column("site_subtitle", sa.String(120), nullable=False, server_default=""),
        sa.Column("footer_copyright", sa.String(160)),
        sa.Column("icp_number", sa.String(64), nullable=False, server_default=""),
        sa.Column("police_filing_number", sa.String(64), nullable=False, server_default=""),
        sa.Column("police_filing_url", sa.String(2083)),
        sa.Column("footer_note", sa.String(320), nullable=False, server_default=""),
        sa.Column("default_locale", sa.String(5), nullable=False, server_default="zh-CN"),
    )
    for column in columns:
        op.add_column(SETTINGS_TABLE, column)
    op.create_check_constraint("locale", SETTINGS_TABLE, "default_locale IN ('zh-CN', 'en-US')")
    column_names = ", ".join(column.name for column in columns)
    op.execute(f"GRANT UPDATE ({column_names}) ON {SETTINGS_TABLE} TO kf_oj_platform")
    op.create_table(
        IMAGES_TABLE,
        sa.Column("kind", sa.String(7), primary_key=True),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("media_type", sa.String(32), nullable=False),
        sa.Column("content", sa.LargeBinary, nullable=False),
        sa.CheckConstraint("kind IN ('logo', 'favicon')", name="kind"),
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {IMAGES_TABLE} TO kf_oj_platform")


def downgrade():
    op.drop_table(IMAGES_TABLE)
    op.drop_constraint("locale", SETTINGS_TABLE, type_="check")
    for column in (
        "default_locale",
        "footer_note",
        "police_filing_url",
        "police_filing_number",
        "icp_number",
        "footer_copyright",
        "site_subtitle",
    ):
        op.drop_column(SETTINGS_TABLE, column)
