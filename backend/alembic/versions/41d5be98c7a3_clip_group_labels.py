"""Separate developer annotations for exact recommendation intervals."""
from alembic import context, op
import sqlalchemy as sa

revision = "41d5be98c7a3"
down_revision = "86f98b0ad10a"
branch_labels = None
depends_on = None

ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    if not context.is_offline_mode() and sa.inspect(op.get_bind()).has_table("clip_group_labels"):
        return
    op.create_table(
        "clip_group_labels",
        sa.Column("id", ID, primary_key=True, autoincrement=True),
        sa.Column("source_id", ID, sa.ForeignKey("clip_sources.id"), nullable=False),
        sa.Column("revision_id", ID, sa.ForeignKey("clip_revisions.id"), nullable=False),
        sa.Column("start_frame", sa.Integer(), nullable=False),
        sa.Column("end_frame", sa.Integer(), nullable=False),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("person", sa.String(64)),
        sa.Column("created_by", ID, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("source_id", "start_frame", "end_frame", name="uq_clip_group_range"),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci",
    )


def downgrade() -> None:
    op.drop_table("clip_group_labels")
