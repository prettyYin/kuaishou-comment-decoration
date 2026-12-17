"""add audit soft delete columns and visibility created_by

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-15 10:30:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "b2c3d4e5f6a7"
down_revision: Union[str, Sequence[str], None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


ENTITY_TABLES: tuple[str, ...] = (
    "brands",
    "brand_spus",
    "users",
    "roles",
    "feishu_notification_groups",
    "feishu_webhooks",
    "live_rooms",
    "materials",
    "comment_groups",
    "comment_items",
    "packaging_orders",
    "yunyeka_goods_mappings",
    "auto_packaging_rules",
    "creator_accounts",
    "credential_pool_items",
    "external_credentials",
    "kuaishou_oauth_accounts",
    "system_configs",
    "announcements",
)


def _bigint_type() -> sa.TypeEngine:
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _ensure_audit_columns(
    table_name: str,
    *,
    include_soft_delete: bool,
    include_created_by: bool = True,
) -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table(table_name):
        return

    cols = {c["name"] for c in inspector.get_columns(table_name)}
    indexes = {idx["name"] for idx in inspector.get_indexes(table_name) if idx.get("name")}

    added_created_at = False
    added_updated_at = False

    with op.batch_alter_table(table_name) as batch_op:
        if "created_at" not in cols:
            batch_op.add_column(
                sa.Column(
                    "created_at",
                    sa.DateTime(),
                    nullable=True,
                    server_default=sa.text("CURRENT_TIMESTAMP"),
                )
            )
            added_created_at = True
        if "updated_at" not in cols:
            batch_op.add_column(
                sa.Column(
                    "updated_at",
                    sa.DateTime(),
                    nullable=True,
                    server_default=sa.text("CURRENT_TIMESTAMP"),
                )
            )
            added_updated_at = True
        if include_created_by and "created_by" not in cols:
            batch_op.add_column(sa.Column("created_by", _bigint_type(), nullable=True))
            if f"ix_{table_name}_created_by" not in indexes:
                batch_op.create_index(f"ix_{table_name}_created_by", ["created_by"], unique=False)
        if "updated_by" not in cols:
            batch_op.add_column(sa.Column("updated_by", _bigint_type(), nullable=True))
            if f"ix_{table_name}_updated_by" not in indexes:
                batch_op.create_index(f"ix_{table_name}_updated_by", ["updated_by"], unique=False)
        if include_soft_delete:
            if "deleted_at" not in cols:
                batch_op.add_column(sa.Column("deleted_at", sa.DateTime(), nullable=True))
                if f"ix_{table_name}_deleted_at" not in indexes:
                    batch_op.create_index(f"ix_{table_name}_deleted_at", ["deleted_at"], unique=False)
            if "deleted_by" not in cols:
                batch_op.add_column(sa.Column("deleted_by", _bigint_type(), nullable=True))
                if f"ix_{table_name}_deleted_by" not in indexes:
                    batch_op.create_index(f"ix_{table_name}_deleted_by", ["deleted_by"], unique=False)

    # Refresh index check for pre-existing columns without indexes
    inspector = sa.inspect(bind)
    indexes = {idx["name"] for idx in inspector.get_indexes(table_name) if idx.get("name")}
    with op.batch_alter_table(table_name) as batch_op:
        if include_created_by and f"ix_{table_name}_created_by" not in indexes:
            batch_op.create_index(f"ix_{table_name}_created_by", ["created_by"], unique=False)
        if f"ix_{table_name}_updated_by" not in indexes:
            batch_op.create_index(f"ix_{table_name}_updated_by", ["updated_by"], unique=False)
        if include_soft_delete:
            if f"ix_{table_name}_deleted_at" not in indexes:
                batch_op.create_index(f"ix_{table_name}_deleted_at", ["deleted_at"], unique=False)
            if f"ix_{table_name}_deleted_by" not in indexes:
                batch_op.create_index(f"ix_{table_name}_deleted_by", ["deleted_by"], unique=False)

    if added_created_at:
        op.execute(
            sa.text(
                f"UPDATE {table_name} SET created_at = COALESCE(updated_at, CURRENT_TIMESTAMP) "
                "WHERE created_at IS NULL"
            )
        )
        with op.batch_alter_table(table_name) as batch_op:
            batch_op.alter_column("created_at", existing_type=sa.DateTime(), nullable=False)
    if added_updated_at:
        op.execute(
            sa.text(
                f"UPDATE {table_name} SET updated_at = COALESCE(created_at, CURRENT_TIMESTAMP) "
                "WHERE updated_at IS NULL"
            )
        )
        with op.batch_alter_table(table_name) as batch_op:
            batch_op.alter_column("updated_at", existing_type=sa.DateTime(), nullable=False)


def _drop_comment_groups_unique_constraint() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("comment_groups"):
        return

    uqs = inspector.get_unique_constraints("comment_groups")
    target_cols = {"brand_id", "package_type", "name"}
    named_to_drop = [
        uq["name"]
        for uq in uqs
        if uq.get("name") and set(uq.get("column_names") or []) == target_cols
    ]

    named_set = set(named_to_drop)
    indexes = inspector.get_indexes("comment_groups")
    unique_idx_to_drop = [
        idx["name"]
        for idx in indexes
        if idx.get("unique")
        and idx.get("name")
        and idx["name"] not in named_set
        and not idx["name"].startswith("sqlite_autoindex_")
        and set(idx.get("column_names") or []) == target_cols
    ]

    if named_to_drop or unique_idx_to_drop:
        with op.batch_alter_table("comment_groups", recreate="auto") as batch_op:
            for uq_name in named_to_drop:
                batch_op.drop_constraint(uq_name, type_="unique")
            for idx_name in unique_idx_to_drop:
                batch_op.drop_index(idx_name)

    # Ensure non-unique composite index exists
    inspector = sa.inspect(bind)
    existing_idx_names = {
        idx["name"] for idx in inspector.get_indexes("comment_groups") if idx.get("name")
    }
    if "ix_comment_groups_brand_type_creator_name" not in existing_idx_names:
        op.create_index(
            "ix_comment_groups_brand_type_creator_name",
            "comment_groups",
            ["brand_id", "package_type", "created_by", "name"],
            unique=False,
        )


def upgrade() -> None:
    if context.is_offline_mode():
        # Emit MySQL/SQLite-compatible offline DDL without calling sa.inspect()
        tables_missing_created_at = {"yunyeka_goods_mappings", "external_credentials", "system_configs"}
        tables_missing_updated_at = {"roles", "feishu_webhooks", "comment_groups", "comment_items", "visibility_logs"}
        for tbl in ENTITY_TABLES:
            if tbl in tables_missing_created_at:
                op.add_column(
                    tbl,
                    sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
                )
            if tbl in tables_missing_updated_at:
                op.add_column(
                    tbl,
                    sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
                )
            op.add_column(tbl, sa.Column("updated_by", _bigint_type(), nullable=True))
            op.create_index(f"ix_{tbl}_updated_by", tbl, ["updated_by"], unique=False)
            if tbl != "users":
                op.add_column(tbl, sa.Column("deleted_at", sa.DateTime(), nullable=True))
                op.create_index(f"ix_{tbl}_deleted_at", tbl, ["deleted_at"], unique=False)
            op.add_column(tbl, sa.Column("deleted_by", _bigint_type(), nullable=True))
            op.create_index(f"ix_{tbl}_deleted_by", tbl, ["deleted_by"], unique=False)

        op.add_column("visibility_logs", sa.Column("created_by", _bigint_type(), nullable=True))
        op.create_index("ix_visibility_logs_created_by", "visibility_logs", ["created_by"], unique=False)
        op.add_column("visibility_logs", sa.Column("updated_by", _bigint_type(), nullable=True))
        op.create_index("ix_visibility_logs_updated_by", "visibility_logs", ["updated_by"], unique=False)
        op.add_column(
            "visibility_logs",
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        )
        op.drop_constraint("uq_comment_groups_brand_package_type_name", "comment_groups", type_="unique")
        op.create_index(
            "ix_comment_groups_brand_type_creator_name",
            "comment_groups",
            ["brand_id", "package_type", "created_by", "name"],
            unique=False,
        )
        op.execute(
            sa.text(
                "UPDATE visibility_logs SET created_by = operator_id "
                "WHERE created_by IS NULL AND operator_id IS NOT NULL"
            )
        )
        return

    for tbl in ENTITY_TABLES:
        _ensure_audit_columns(tbl, include_soft_delete=True, include_created_by=True)

    _ensure_audit_columns("visibility_logs", include_soft_delete=False, include_created_by=True)
    _drop_comment_groups_unique_constraint()

    # Backfill visibility_logs.created_by and updated_at
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("visibility_logs"):
        op.execute(
            sa.text(
                "UPDATE visibility_logs SET created_by = operator_id "
                "WHERE created_by IS NULL AND operator_id IS NOT NULL"
            )
        )
        op.execute(
            sa.text(
                "UPDATE visibility_logs SET updated_at = COALESCE(created_at, CURRENT_TIMESTAMP) "
                "WHERE updated_at IS NULL"
            )
        )


def downgrade() -> None:
    if context.is_offline_mode():
        return

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("comment_groups"):
        idxs = {i["name"] for i in inspector.get_indexes("comment_groups") if i.get("name")}
        if "ix_comment_groups_brand_type_creator_name" in idxs:
            with op.batch_alter_table("comment_groups") as batch_op:
                batch_op.drop_index("ix_comment_groups_brand_type_creator_name")

    if inspector.has_table("visibility_logs"):
        cols = {c["name"] for c in inspector.get_columns("visibility_logs")}
        idxs = {i["name"] for i in inspector.get_indexes("visibility_logs") if i.get("name")}
        with op.batch_alter_table("visibility_logs") as batch_op:
            for idx_name in ("ix_visibility_logs_created_by", "ix_visibility_logs_updated_by"):
                if idx_name in idxs:
                    batch_op.drop_index(idx_name)
            for col_name in ("created_by", "updated_by", "updated_at"):
                if col_name in cols:
                    batch_op.drop_column(col_name)

    for tbl in reversed(ENTITY_TABLES):
        if not inspector.has_table(tbl):
            continue
        cols = {c["name"] for c in inspector.get_columns(tbl)}
        idxs = {i["name"] for i in inspector.get_indexes(tbl) if i.get("name")}
        with op.batch_alter_table(tbl) as batch_op:
            for idx_name in (f"ix_{tbl}_updated_by", f"ix_{tbl}_deleted_by"):
                if idx_name in idxs:
                    batch_op.drop_index(idx_name)
            if tbl != "users" and f"ix_{tbl}_deleted_at" in idxs:
                batch_op.drop_index(f"ix_{tbl}_deleted_at")
            for col_name in ("updated_by", "deleted_by"):
                if col_name in cols:
                    batch_op.drop_column(col_name)
            if tbl != "users" and "deleted_at" in cols:
                batch_op.drop_column("deleted_at")
