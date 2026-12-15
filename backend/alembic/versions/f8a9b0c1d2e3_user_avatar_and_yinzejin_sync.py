"""Add user avatar_path, transfer legacy materials/orders to yinzejin, and exempt pure viewers from forced reset.

Revision ID: f8a9b0c1d2e3
Revises: e7f8a9b0c1d2
Create Date: 2026-12-10 18:00:00.000000
"""
from __future__ import annotations

from alembic import context, op
import sqlalchemy as sa


revision = "f8a9b0c1d2e3"
down_revision = "e7f8a9b0c1d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("avatar_path", sa.String(length=255), nullable=True))

    if not context.is_offline_mode():
        bind = op.get_bind()

        # 1. Transfer historical materials & packaging orders (owned by super_admin or NULL) to yinzejin
        yinzejin_id = bind.execute(
            sa.text("SELECT id FROM users WHERE username = 'yinzejin' AND is_deleted = 0 LIMIT 1")
        ).scalar()
        if yinzejin_id is not None:
            super_admin_ids = [
                row[0]
                for row in bind.execute(
                    sa.text(
                        "SELECT DISTINCT ur.user_id FROM user_roles ur "
                        "JOIN roles r ON r.id = ur.role_id "
                        "WHERE r.code = 'super_admin'"
                    )
                ).fetchall()
            ]
            if super_admin_ids:
                bind.execute(
                    sa.text(
                        "UPDATE materials SET created_by = :target_id "
                        "WHERE created_by IS NULL OR created_by IN :sa_ids"
                    ).bindparams(sa.bindparam("sa_ids", expanding=True)),
                    {"target_id": yinzejin_id, "sa_ids": super_admin_ids},
                )
                bind.execute(
                    sa.text(
                        "UPDATE packaging_orders SET created_by = :target_id "
                        "WHERE created_by IS NULL OR created_by IN :sa_ids"
                    ).bindparams(sa.bindparam("sa_ids", expanding=True)),
                    {"target_id": yinzejin_id, "sa_ids": super_admin_ids},
                )
            else:
                bind.execute(
                    sa.text("UPDATE materials SET created_by = :target_id WHERE created_by IS NULL"),
                    {"target_id": yinzejin_id},
                )
                bind.execute(
                    sa.text("UPDATE packaging_orders SET created_by = :target_id WHERE created_by IS NULL"),
                    {"target_id": yinzejin_id},
                )

        # 2. Clear must_change_password for pure viewer users
        pure_viewer_ids = [
            row[0]
            for row in bind.execute(
                sa.text(
                    "SELECT ur.user_id FROM user_roles ur "
                    "JOIN roles r ON r.id = ur.role_id "
                    "GROUP BY ur.user_id "
                    "HAVING COUNT(*) = 1 AND MAX(r.code) = 'viewer'"
                )
            ).fetchall()
        ]
        if pure_viewer_ids:
            bind.execute(
                sa.text(
                    "UPDATE users SET must_change_password = 0 WHERE id IN :viewer_ids"
                ).bindparams(sa.bindparam("viewer_ids", expanding=True)),
                {"viewer_ids": pure_viewer_ids},
            )


def downgrade() -> None:
    op.drop_column("users", "avatar_path")
