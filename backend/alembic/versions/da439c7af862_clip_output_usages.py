"""Credit each placement once after successful export."""
import sqlalchemy as sa
from alembic import op

revision = "da439c7af862"
down_revision = "c3718ae021fb"
branch_labels = None
depends_on = None


def upgrade():
    key = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
    op.create_table(
        "clip_output_usages",
        sa.Column("output_id", key, sa.ForeignKey("clip_jobs.id"), primary_key=True),
        sa.Column("start_frame", sa.Integer(), primary_key=True),
        sa.Column("asset_id", key, sa.ForeignKey("clip_assets.id"), nullable=False),
        mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci",
    )
    op.create_index("ix_clip_output_usages_asset_id", "clip_output_usages", ["asset_id"])


def downgrade():
    op.drop_table("clip_output_usages")
