"""add spu_id to auto_packaging_rules

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-17 03:10:00.000000
"""

from __future__ import annotations

import json
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e5f6a7b8c9d0"
down_revision: Union[str, Sequence[str], None] = "d4e5f6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BIGINT_TYPE = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _extract_group_ids(raw_modes: object) -> list[int]:
    modes = raw_modes
    if isinstance(raw_modes, str):
        try:
            modes = json.loads(raw_modes)
        except Exception:
            return []
    if not isinstance(modes, list):
        return []
    gids: list[int] = []
    for m in modes:
        if not isinstance(m, dict):
            continue
        if m.get("group_id") is not None:
            try:
                gids.append(int(m["group_id"]))
            except Exception:
                pass
        allocs = m.get("group_allocations") or []
        if isinstance(allocs, list):
            for a in allocs:
                if isinstance(a, dict) and a.get("group_id") is not None:
                    try:
                        gids.append(int(a["group_id"]))
                    except Exception:
                        pass
    return list(dict.fromkeys(gids))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    dialect = bind.dialect.name

    if inspector.has_table("auto_packaging_rules"):
        cols = {c["name"] for c in inspector.get_columns("auto_packaging_rules")}
        if "spu_id" not in cols:
            with op.batch_alter_table("auto_packaging_rules") as batch_op:
                batch_op.add_column(sa.Column("spu_id", BIGINT_TYPE, nullable=True))
                batch_op.create_index("ix_auto_packaging_rules_spu_id", ["spu_id"])
                if dialect != "sqlite":
                    batch_op.create_foreign_key(
                        "fk_auto_packaging_rules_spu_id",
                        "brand_spus",
                        ["spu_id"],
                        ["id"],
                        ondelete="SET NULL",
                    )

        # Backfill spu_id on existing rules when referenced comment groups point to one SPU
        if inspector.has_table("comment_groups"):
            rows = bind.execute(
                sa.text(
                    "SELECT id, brand_id, modes_config FROM auto_packaging_rules WHERE spu_id IS NULL"
                )
            ).fetchall()
            for rule_id, rule_brand_id, modes_raw in rows:
                gids = _extract_group_ids(modes_raw)
                if not gids:
                    continue
                placeholders = ", ".join(f":g{i}" for i in range(len(gids)))
                params = {f"g{i}": gid for i, gid in enumerate(gids)}
                grp_rows = bind.execute(
                    sa.text(
                        f"SELECT id, brand_id, spu_id FROM comment_groups WHERE id IN ({placeholders})"
                    ),
                    params,
                ).fetchall()
                spu_candidates = {
                    int(spu_val)
                    for _, g_brand_id, spu_val in grp_rows
                    if spu_val is not None
                    and (rule_brand_id is None or g_brand_id is None or g_brand_id == rule_brand_id)
                }
                if len(spu_candidates) == 1:
                    inferred_spu = next(iter(spu_candidates))
                    bind.execute(
                        sa.text("UPDATE auto_packaging_rules SET spu_id = :spu_id WHERE id = :id"),
                        {"spu_id": inferred_spu, "id": rule_id},
                    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("auto_packaging_rules"):
        cols = {c["name"] for c in inspector.get_columns("auto_packaging_rules")}
        if "spu_id" in cols:
            with op.batch_alter_table("auto_packaging_rules") as batch_op:
                batch_op.drop_index("ix_auto_packaging_rules_spu_id")
                batch_op.drop_column("spu_id")
