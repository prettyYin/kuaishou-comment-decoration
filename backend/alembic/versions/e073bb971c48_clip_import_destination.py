"""Separate editable material cuts from benchmark cuts without renumbering old media."""
from alembic import op
import sqlalchemy as sa

revision = "e073bb971c48"
down_revision = "df8b29c1a701"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("clip_uploads", sa.Column("destination", sa.String(12), nullable=False, server_default="benchmark"))
    with op.batch_alter_table("clip_sources") as table:
        table.add_column(sa.Column("destination", sa.String(12), nullable=False, server_default="legacy"))
        table.drop_constraint("uq_clip_sources_product_hash", type_="unique")
        table.create_unique_constraint("uq_clip_sources_destination", ["spu_id", "destination", "content_sha256"])


def downgrade():
    if not op.get_context().as_sql and op.get_bind().execute(sa.text(
            "SELECT 1 FROM clip_sources GROUP BY spu_id, content_sha256 HAVING COUNT(*) > 1")).first():
        raise RuntimeError("同一文件已分别导入两库，请保留独立修订，不能直接回退")
    with op.batch_alter_table("clip_sources") as table:
        table.drop_constraint("uq_clip_sources_destination", type_="unique")
        table.drop_column("destination")
        table.create_unique_constraint("uq_clip_sources_product_hash", ["spu_id", "content_sha256"])
    op.drop_column("clip_uploads", "destination")
