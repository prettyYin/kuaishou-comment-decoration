"""add in_app_notification_reads table for per-user broadcast read state

Revision ID: f1a2b3c4d5e6
Revises: c4d5e6f7a8b9
Create Date: 2026-12-17 14:35:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, Sequence[str], None] = "c4d5e6f7a8b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _bigint_type() -> sa.TypeEngine:
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("in_app_notification_reads"):
        return

    op.create_table(
        "in_app_notification_reads",
        sa.Column("id", _bigint_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "notification_id",
            _bigint_type(),
            sa.ForeignKey("in_app_notifications.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            _bigint_type(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("read_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "notification_id",
            "user_id",
            name="uq_in_app_notif_reads_notif_user",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )
    op.create_index(
        "ix_in_app_notification_reads_notification_id",
        "in_app_notification_reads",
        ["notification_id"],
    )
    op.create_index(
        "ix_in_app_notification_reads_user_id",
        "in_app_notification_reads",
        ["user_id"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("in_app_notification_reads"):
        return

    indexes = {idx["name"] for idx in inspector.get_indexes("in_app_notification_reads")}
    if "ix_in_app_notification_reads_user_id" in indexes:
        op.drop_index("ix_in_app_notification_reads_user_id", table_name="in_app_notification_reads")
    if "ix_in_app_notification_reads_notification_id" in indexes:
        op.drop_index("ix_in_app_notification_reads_notification_id", table_name="in_app_notification_reads")
    op.drop_table("in_app_notification_reads")
