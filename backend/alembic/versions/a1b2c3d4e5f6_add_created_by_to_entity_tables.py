"""add_created_by_to_entity_tables

Revision ID: a1b2c3d4e5f6
Revises: 54b796bf0f27
Create Date: 2026-12-15 10:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "54b796bf0f27"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TARGET_TABLES = (
    "brands",
    "brand_spus",
    "users",
    "roles",
    "feishu_notification_groups",
    "feishu_webhooks",
    "live_rooms",
    "comment_items",
    "yunyeka_goods_mappings",
    "external_credentials",
    "system_configs",
)


def _bigint_type() -> sa.TypeEngine:
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    if context.is_offline_mode():
        for tbl in TARGET_TABLES:
            op.add_column(tbl, sa.Column("created_by", _bigint_type(), nullable=True))
            op.create_index(f"ix_{tbl}_created_by", tbl, ["created_by"], unique=False)
        return

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for tbl in TARGET_TABLES:
        if not inspector.has_table(tbl):
            continue
        cols = {c["name"] for c in inspector.get_columns(tbl)}
        idxs = {i["name"] for i in inspector.get_indexes(tbl)}
        idx_name = f"ix_{tbl}_created_by"
        with op.batch_alter_table(tbl, schema=None) as batch_op:
            if "created_by" not in cols:
                batch_op.add_column(sa.Column("created_by", _bigint_type(), nullable=True))
            if idx_name not in idxs:
                batch_op.create_index(idx_name, ["created_by"], unique=False)


def downgrade() -> None:
    if context.is_offline_mode():
        for tbl in reversed(TARGET_TABLES):
            op.drop_index(f"ix_{tbl}_created_by", table_name=tbl)
            op.drop_column(tbl, "created_by")
        return

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for tbl in reversed(TARGET_TABLES):
        if not inspector.has_table(tbl):
            continue
        cols = {c["name"] for c in inspector.get_columns(tbl)}
        idxs = {i["name"] for i in inspector.get_indexes(tbl)}
        idx_name = f"ix_{tbl}_created_by"
        with op.batch_alter_table(tbl, schema=None) as batch_op:
            if idx_name in idxs:
                batch_op.drop_index(idx_name)
            if "created_by" in cols:
                batch_op.drop_column("created_by")
