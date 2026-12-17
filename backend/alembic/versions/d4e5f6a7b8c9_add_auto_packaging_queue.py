"""add auto_packaging_queue_items table

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-17 02:35:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d4e5f6a7b8c9"
down_revision: Union[str, Sequence[str], None] = "c3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BIGINT_TYPE = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("auto_packaging_queue_items"):
        op.create_table(
            "auto_packaging_queue_items",
            sa.Column("id", BIGINT_TYPE, autoincrement=True, nullable=False),
            sa.Column("rule_id", BIGINT_TYPE, nullable=False),
            sa.Column("run_id", BIGINT_TYPE, nullable=True),
            sa.Column("material_id", BIGINT_TYPE, nullable=False),
            sa.Column("photo_id", sa.String(length=64), nullable=False),
            sa.Column("photo_name", sa.String(length=255), nullable=True),
            sa.Column("yunyeka_goods_id", sa.Integer(), nullable=False),
            sa.Column("mode_config", sa.JSON(), nullable=False),
            sa.Column("estimated_cost", sa.Numeric(precision=14, scale=2), nullable=False),
            sa.Column("sort_order", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False),
            sa.Column("packaging_order_id", BIGINT_TYPE, nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("metrics_snapshot", sa.JSON(), nullable=True),
            sa.Column("processed_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["rule_id"],
                ["auto_packaging_rules.id"],
                name="fk_auto_packaging_queue_rule_id",
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["run_id"],
                ["auto_packaging_runs.id"],
                name="fk_auto_packaging_queue_run_id",
                ondelete="SET NULL",
            ),
            sa.ForeignKeyConstraint(
                ["material_id"],
                ["materials.id"],
                name="fk_auto_packaging_queue_material_id",
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id"),
            mysql_charset="utf8mb4",
            mysql_collate="utf8mb4_unicode_ci",
        )
        op.create_index(
            "ix_auto_packaging_queue_items_rule_id",
            "auto_packaging_queue_items",
            ["rule_id"],
        )
        op.create_index(
            "ix_auto_packaging_queue_items_run_id",
            "auto_packaging_queue_items",
            ["run_id"],
        )
        op.create_index(
            "ix_auto_packaging_queue_items_material_id",
            "auto_packaging_queue_items",
            ["material_id"],
        )
        op.create_index(
            "ix_auto_packaging_queue_items_photo_id",
            "auto_packaging_queue_items",
            ["photo_id"],
        )
        op.create_index(
            "ix_auto_packaging_queue_items_yunyeka_goods_id",
            "auto_packaging_queue_items",
            ["yunyeka_goods_id"],
        )
        op.create_index(
            "ix_auto_packaging_queue_items_status",
            "auto_packaging_queue_items",
            ["status"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("auto_packaging_queue_items"):
        op.drop_table("auto_packaging_queue_items")
