"""add oauth_account_id to materials

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-07 21:20:00.000000

"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "c9d0e1f2a3b4"
down_revision = "b8c9d0e1f2a3"
branch_labels = None
depends_on = None


BIGINT_TYPE = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    with op.batch_alter_table("materials", schema=None) as batch_op:
        batch_op.add_column(sa.Column("oauth_account_id", BIGINT_TYPE, nullable=True))
        batch_op.create_index("ix_materials_oauth_account_id", ["oauth_account_id"], unique=False)
        batch_op.create_foreign_key(
            "fk_materials_oauth_account_id",
            "kuaishou_oauth_accounts",
            ["oauth_account_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("materials", schema=None) as batch_op:
        batch_op.drop_constraint("fk_materials_oauth_account_id", type_="foreignkey")
        batch_op.drop_index("ix_materials_oauth_account_id")
        batch_op.drop_column("oauth_account_id")
