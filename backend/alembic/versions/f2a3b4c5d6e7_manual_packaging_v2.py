"""manual packaging v2

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
Create Date: 2026-12-08 15:50:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f2a3b4c5d6e7"
down_revision: Union[str, Sequence[str], None] = "e1f2a3b4c5d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("yunyeka_goods_mappings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "display_name",
                sa.String(length=200),
                nullable=False,
                server_default=sa.text("''"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "packaging_kind",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'text_comment'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "requires_comments",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            )
        )
        batch_op.create_index(
            "ix_yunyeka_goods_mappings_packaging_kind",
            ["packaging_kind"],
            unique=False,
        )

    op.execute(
        sa.text(
            "UPDATE yunyeka_goods_mappings SET display_name = goods_name "
            "WHERE display_name = '' OR display_name IS NULL"
        )
    )

    with op.batch_alter_table("packaging_orders", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "packaging_kind",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'text_comment'"),
            )
        )
        batch_op.add_column(
            sa.Column("goods_display_name", sa.String(length=200), nullable=True)
        )
        batch_op.add_column(sa.Column("group_allocations", sa.JSON(), nullable=True))
        batch_op.create_index(
            "ix_packaging_orders_packaging_kind",
            ["packaging_kind"],
            unique=False,
        )

    op.execute(
        sa.text(
            "UPDATE packaging_orders SET packaging_kind = 'image_comment' "
            "WHERE package_type = 'refined'"
        )
    )

    with op.batch_alter_table("comment_items", schema=None) as batch_op:
        batch_op.add_column(sa.Column("reply_content", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("comment_items", schema=None) as batch_op:
        batch_op.drop_column("reply_content")

    with op.batch_alter_table("packaging_orders", schema=None) as batch_op:
        batch_op.drop_index("ix_packaging_orders_packaging_kind")
        batch_op.drop_column("group_allocations")
        batch_op.drop_column("goods_display_name")
        batch_op.drop_column("packaging_kind")

    with op.batch_alter_table("yunyeka_goods_mappings", schema=None) as batch_op:
        batch_op.drop_index("ix_yunyeka_goods_mappings_packaging_kind")
        batch_op.drop_column("requires_comments")
        batch_op.drop_column("packaging_kind")
        batch_op.drop_column("display_name")
