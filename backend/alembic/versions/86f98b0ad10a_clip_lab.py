"""Create local clip sources, resumable uploads, revisions and the processing queue."""

from alembic import context, op
import sqlalchemy as sa

revision = "86f98b0ad10a"
down_revision = "f1a2b3c4d5e6"
branch_labels = None
depends_on = None

ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
MYSQL = dict(mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci")


def _create(name, *columns, indexes=()):
    if not context.is_offline_mode() and sa.inspect(op.get_bind()).has_table(name):
        return
    op.create_table(
        name,
        sa.Column("id", ID, primary_key=True, autoincrement=True),
        sa.Column("created_by", ID, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        *columns,
        **MYSQL,
    )
    for suffix, keys in indexes:
        op.create_index(f"ix_{name}_{suffix}", name, keys)


def upgrade() -> None:
    _create(
        "clip_sources",
        sa.Column("brand_id", ID, sa.ForeignKey("brands.id"), nullable=False),
        sa.Column("spu_id", ID, sa.ForeignKey("brand_spus.id"), nullable=False),
        sa.Column("original_name", sa.String(255), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", ID, nullable=False),
        sa.Column("storage_key", sa.String(180), nullable=False),
        sa.Column("stream_info", sa.JSON()),
        sa.Column("work_key", sa.String(180)),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("deleted_at", sa.DateTime()),
        sa.Column("deleted_by", ID),
        sa.UniqueConstraint("spu_id", "content_sha256", name="uq_clip_sources_product_hash"),
        indexes=[
            ("deleted_at", ["deleted_at"]), ("deleted_by", ["deleted_by"]),
            ("brand_created", ["brand_id", "created_at"]),
        ],
    )
    _create(
        "clip_uploads",
        sa.Column("batch_id", sa.String(64), nullable=False),
        sa.Column("upload_key", sa.String(32), nullable=False),
        sa.Column("brand_id", ID, sa.ForeignKey("brands.id"), nullable=False),
        sa.Column("spu_id", ID, sa.ForeignKey("brand_spus.id"), nullable=False),
        sa.Column("original_name", sa.String(255), nullable=False),
        sa.Column("size_bytes", ID, nullable=False),
        sa.Column("source_id", ID, sa.ForeignKey("clip_sources.id")),
        sa.Column("duplicate", sa.Boolean(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        indexes=[("source_id", ["source_id"]), ("batch_id", ["batch_id"]), ("expires_at", ["expires_at"])],
    )
    _create(
        "clip_revisions",
        sa.Column("source_id", ID, sa.ForeignKey("clip_sources.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("cuts", sa.JSON(), nullable=False),
        sa.UniqueConstraint("source_id", "version", name="uq_clip_revisions_source_version"),
    )
    _create(
        "clip_jobs",
        sa.Column("source_id", ID, sa.ForeignKey("clip_sources.id"), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("revision_id", ID, sa.ForeignKey("clip_revisions.id")),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("lease_until", sa.DateTime()),
        sa.Column("progress", sa.Integer(), nullable=False),
        sa.Column("error", sa.String(500)),
        sa.Column("result", sa.JSON()),
        indexes=[("status_id", ["status", "id"]), ("source_kind", ["source_id", "kind", "id"])],
    )


def downgrade() -> None:
    for table in ("clip_jobs", "clip_revisions", "clip_uploads", "clip_sources"):
        op.drop_table(table)
