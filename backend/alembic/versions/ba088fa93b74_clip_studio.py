"""Persistent locks and output history, including development comparisons."""
import sqlalchemy as sa
from alembic import op

revision = "ba088fa93b74"
down_revision = "da439c7af862"
branch_labels = None
depends_on = None


def upgrade():
    key = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
    opts = dict(mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci")
    op.create_table("clip_locks",
        sa.Column("user_id", key, sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("source_id", key, sa.ForeignKey("clip_sources.id"), primary_key=True),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("items", sa.JSON, nullable=False), **opts)
    op.create_table("clip_outputs",
        sa.Column("job_id", key, sa.ForeignKey("clip_jobs.id"), primary_key=True),
        sa.Column("user_id", key, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("source_id", key, sa.ForeignKey("clip_sources.id"), nullable=False),
        sa.Column("parent_id", key, sa.ForeignKey("clip_jobs.id")),
        sa.Column("batch", sa.String(32), nullable=False),
        sa.Column("reservation", sa.String(64), unique=True),
        sa.Column("trial", sa.Boolean, nullable=False),
        sa.Column("submitted", sa.DateTime, nullable=False),
        sa.Column("deleted_at", sa.DateTime),
        sa.Column("filename", sa.String(250), unique=True),
        sa.Column("estimate", key, nullable=False),
        sa.Column("details", sa.JSON, nullable=False), **opts)
    op.create_index("ix_output_history", "clip_outputs", ["user_id", "source_id"])
    op.create_index("ix_clip_outputs_batch", "clip_outputs", ["batch"])
    op.create_table("clip_output_serials",
        sa.Column("prefix", sa.String(240), primary_key=True),
        sa.Column("serial", sa.Integer, nullable=False), **opts)
    op.create_table("clip_placements",
        sa.Column("output_id", key, sa.ForeignKey("clip_outputs.job_id"), primary_key=True),
        sa.Column("start_frame", sa.Integer, primary_key=True),
        sa.Column("asset_id", key, sa.ForeignKey("clip_assets.id"), primary_key=True),
        sa.Column("details", sa.JSON, nullable=False), **opts)
    op.create_index("ix_clip_placements_asset_id", "clip_placements", ["asset_id"])


def downgrade():
    for name in ("clip_placements", "clip_output_serials", "clip_outputs", "clip_locks"):
        op.drop_table(name)
