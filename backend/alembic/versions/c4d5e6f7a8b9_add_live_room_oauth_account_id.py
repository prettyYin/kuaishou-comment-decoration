"""add oauth_account_id to live_rooms

Revision ID: c4d5e6f7a8b9
Revises: e5f6a7b8c9d0
Create Date: 2026-12-17 10:45:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c4d5e6f7a8b9"
down_revision: Union[str, Sequence[str], None] = "e5f6a7b8c9d0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _bigint_type() -> sa.TypeEngine:
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("live_rooms"):
        return

    cols = {c["name"] for c in inspector.get_columns("live_rooms")}
    if "oauth_account_id" not in cols:
        op.add_column(
            "live_rooms",
            sa.Column("oauth_account_id", _bigint_type(), nullable=True),
        )

    indexes = {idx["name"] for idx in inspector.get_indexes("live_rooms")}
    if "ix_live_rooms_oauth_account_id" not in indexes:
        op.create_index(
            "ix_live_rooms_oauth_account_id",
            "live_rooms",
            ["oauth_account_id"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("live_rooms"):
        return

    indexes = {idx["name"] for idx in inspector.get_indexes("live_rooms")}
    if "ix_live_rooms_oauth_account_id" in indexes:
        op.drop_index("ix_live_rooms_oauth_account_id", table_name="live_rooms")

    cols = {c["name"] for c in inspector.get_columns("live_rooms")}
    if "oauth_account_id" in cols:
        op.drop_column("live_rooms", "oauth_account_id")
