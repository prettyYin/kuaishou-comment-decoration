"""add automation metric filters and material metrics snapshot

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-12-16 22:30:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c3d4e5f6a7b8"
down_revision: Union[str, Sequence[str], None] = "b2c3d4e5f6a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    dialect = bind.dialect.name

    if inspector.has_table("auto_packaging_rules"):
        cols = {c["name"] for c in inspector.get_columns("auto_packaging_rules")}
        with op.batch_alter_table("auto_packaging_rules") as batch_op:
            if "metric_date_mode" not in cols:
                batch_op.add_column(
                    sa.Column(
                        "metric_date_mode",
                        sa.String(24),
                        nullable=False,
                        server_default="recent_7d",
                    )
                )
            if "metric_filters" not in cols:
                batch_op.add_column(
                    sa.Column("metric_filters", sa.JSON(), nullable=True)
                )
            if "metric_sort_by" not in cols:
                batch_op.add_column(
                    sa.Column(
                        "metric_sort_by",
                        sa.String(24),
                        nullable=False,
                        server_default="cost_desc",
                    )
                )
        if dialect == "mysql":
            op.execute(
                sa.text(
                    "UPDATE auto_packaging_rules SET metric_filters = JSON_OBJECT() WHERE metric_filters IS NULL"
                )
            )
        else:
            op.execute(
                sa.text(
                    "UPDATE auto_packaging_rules SET metric_filters = '{}' WHERE metric_filters IS NULL"
                )
            )

    if inspector.has_table("materials"):
        cols = {c["name"] for c in inspector.get_columns("materials")}
        with op.batch_alter_table("materials") as batch_op:
            if "metrics_snapshot" not in cols:
                batch_op.add_column(
                    sa.Column("metrics_snapshot", sa.JSON(), nullable=True)
                )
            if "metrics_updated_at" not in cols:
                batch_op.add_column(
                    sa.Column("metrics_updated_at", sa.DateTime(), nullable=True)
                )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if inspector.has_table("materials"):
        cols = {c["name"] for c in inspector.get_columns("materials")}
        with op.batch_alter_table("materials") as batch_op:
            if "metrics_updated_at" in cols:
                batch_op.drop_column("metrics_updated_at")
            if "metrics_snapshot" in cols:
                batch_op.drop_column("metrics_snapshot")

    if inspector.has_table("auto_packaging_rules"):
        cols = {c["name"] for c in inspector.get_columns("auto_packaging_rules")}
        with op.batch_alter_table("auto_packaging_rules") as batch_op:
            if "metric_sort_by" in cols:
                batch_op.drop_column("metric_sort_by")
            if "metric_filters" in cols:
                batch_op.drop_column("metric_filters")
            if "metric_date_mode" in cols:
                batch_op.drop_column("metric_date_mode")
