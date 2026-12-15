"""comment groups unique by package_type

Revision ID: e1f2a3b4c5d6
Revises: c9d0e1f2a3b4
Create Date: 2026-12-08 12:15:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "e1f2a3b4c5d6"
down_revision: Union[str, Sequence[str], None] = "c9d0e1f2a3b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UQ_NAMING_CONVENTION = {
    "uq": "uq_%(table_name)s_%(column_0_name)s",
}


def _find_unique_constraints(
    inspector: sa.Inspector, table_name: str, target_cols: list[str]
) -> list[str]:
    names: list[str] = []
    for uq in inspector.get_unique_constraints(table_name):
        cols = list(uq.get("column_names") or [])
        if cols == target_cols:
            names.append(uq.get("name") or f"uq_{table_name}_{'_'.join(target_cols)}")
    return names


def _get_inspector(bind: object) -> sa.Inspector | None:
    if context.is_offline_mode():
        return None
    try:
        return sa.inspect(bind)
    except Exception:
        return None


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    inspector = _get_inspector(bind)

    # 1. Defensively clean up any leftover comment_style index/column on comment_items
    if inspector is not None:
        item_cols = {c["name"] for c in inspector.get_columns("comment_items")}
        item_indexes = {
            idx["name"]
            for idx in inspector.get_indexes("comment_items")
            if idx.get("name")
        }
        if "ix_comment_items_comment_style" in item_indexes or "comment_style" in item_cols:
            with op.batch_alter_table("comment_items", schema=None) as batch_op:
                if "ix_comment_items_comment_style" in item_indexes:
                    batch_op.drop_index("ix_comment_items_comment_style")
                if "comment_style" in item_cols:
                    batch_op.drop_column("comment_style")

    # 2. Remove deprecated packaging_comment_styles system config if present
    sys_cfg = sa.table("system_configs", sa.column("key"))
    op.execute(sys_cfg.delete().where(sys_cfg.c.key == "packaging_comment_styles"))

    # 3. Switch comment_groups uniqueness from (brand_id, name) to (brand_id, package_type, name)
    if inspector is not None:
        old_uqs = _find_unique_constraints(inspector, "comment_groups", ["brand_id", "name"])
        new_uqs = _find_unique_constraints(
            inspector, "comment_groups", ["brand_id", "package_type", "name"]
        )
    else:
        old_uqs = ["uq_comment_groups_brand_name"]
        new_uqs = []

    batch_kwargs = {"naming_convention": UQ_NAMING_CONVENTION} if is_sqlite else {}
    with op.batch_alter_table("comment_groups", schema=None, **batch_kwargs) as batch_op:
        for uq_name in old_uqs:
            batch_op.drop_constraint(uq_name, type_="unique")
        if "uq_comment_groups_brand_package_type_name" not in new_uqs:
            batch_op.create_unique_constraint(
                "uq_comment_groups_brand_package_type_name",
                ["brand_id", "package_type", "name"],
            )


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    inspector = _get_inspector(bind)

    if inspector is not None:
        new_uqs = _find_unique_constraints(
            inspector, "comment_groups", ["brand_id", "package_type", "name"]
        )
        old_uqs = _find_unique_constraints(inspector, "comment_groups", ["brand_id", "name"])
    else:
        new_uqs = ["uq_comment_groups_brand_package_type_name"]
        old_uqs = []

    batch_kwargs = {"naming_convention": UQ_NAMING_CONVENTION} if is_sqlite else {}
    with op.batch_alter_table("comment_groups", schema=None, **batch_kwargs) as batch_op:
        for uq_name in new_uqs:
            batch_op.drop_constraint(uq_name, type_="unique")
        if "uq_comment_groups_brand_name" not in old_uqs:
            batch_op.create_unique_constraint(
                "uq_comment_groups_brand_name",
                ["brand_id", "name"],
            )
