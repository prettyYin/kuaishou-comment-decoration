"""add created_by to materials and normalize comment separator

Revision ID: e7f8a9b0c1d2
Revises: d6e7f8a9b0c1
Create Date: 2026-12-10 16:10:00.000000

"""
from __future__ import annotations

import json
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "e7f8a9b0c1d2"
down_revision: Union[str, Sequence[str], None] = "d6e7f8a9b0c1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BIGINT_TYPE = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.add_column("materials", sa.Column("created_by", BIGINT_TYPE, nullable=True))
    op.create_index(op.f("ix_materials_created_by"), "materials", ["created_by"], unique=False)

    if not context.is_offline_mode():
        conn = op.get_bind()
        super_admin_id = conn.execute(
            sa.text(
                "SELECT ur.user_id FROM user_roles ur "
                "JOIN roles r ON r.id = ur.role_id "
                "WHERE r.code = 'super_admin' "
                "ORDER BY ur.user_id ASC LIMIT 1"
            )
        ).scalar()
        if super_admin_id is None:
            super_admin_id = conn.execute(
                sa.text("SELECT id FROM users ORDER BY id ASC LIMIT 1")
            ).scalar()
        if super_admin_id is not None:
            conn.execute(
                sa.text("UPDATE materials SET created_by = :uid WHERE created_by IS NULL"),
                {"uid": int(super_admin_id)},
            )

        rows = conn.execute(
            sa.text("SELECT id, field_mapping FROM yunyeka_goods_mappings WHERE field_mapping IS NOT NULL")
        ).fetchall()
        for row in rows:
            row_id, raw_mapping = row[0], row[1]
            if isinstance(raw_mapping, str):
                try:
                    parsed = json.loads(raw_mapping)
                except Exception:
                    continue
            elif isinstance(raw_mapping, dict):
                parsed = dict(raw_mapping)
            else:
                continue
            changed = False
            for key, rule in parsed.items():
                if isinstance(rule, dict) and rule.get("source") == "comments" and rule.get("separator") != "#":
                    rule["separator"] = "#"
                    changed = True
            if changed:
                conn.execute(
                    sa.text("UPDATE yunyeka_goods_mappings SET field_mapping = :fm WHERE id = :id"),
                    {"fm": json.dumps(parsed, ensure_ascii=False), "id": row_id},
                )


def downgrade() -> None:
    op.drop_index(op.f("ix_materials_created_by"), table_name="materials")
    op.drop_column("materials", "created_by")
