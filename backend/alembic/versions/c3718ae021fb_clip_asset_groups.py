"""Keep a single physical asset and number across all searchable categories."""
import sqlalchemy as sa
from alembic import op

revision = "c3718ae021fb"
down_revision = "b942a1d3e781"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("clip_assets", sa.Column("profile", sa.JSON(), nullable=True))
    op.create_table(
        "clip_asset_groups",
        sa.Column("asset_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
                  sa.ForeignKey("clip_assets.id"), primary_key=True),
        sa.Column("group_name", sa.String(80), primary_key=True),
        mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci",
    )
    op.create_index("ix_clip_group_assets", "clip_asset_groups", ["group_name", "asset_id"])
    op.execute("INSERT INTO clip_asset_groups (asset_id, group_name) SELECT id, category FROM clip_assets")


def downgrade():
    op.drop_table("clip_asset_groups")
    op.drop_column("clip_assets", "profile")
