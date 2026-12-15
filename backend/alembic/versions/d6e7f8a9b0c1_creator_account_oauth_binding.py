"""creator account oauth binding

Revision ID: d6e7f8a9b0c1
Revises: c5d6e7f8a9b0
Create Date: 2026-12-10 14:25:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d6e7f8a9b0c1"
down_revision: Union[str, Sequence[str], None] = "c5d6e7f8a9b0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BIGINT_TYPE = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    with op.batch_alter_table("creator_accounts", schema=None) as batch_op:
        batch_op.add_column(sa.Column("oauth_account_id", BIGINT_TYPE, nullable=True))
        batch_op.add_column(sa.Column("advertiser_id", sa.String(length=64), nullable=True))
        batch_op.create_index(
            "ix_creator_accounts_oauth_account_id",
            ["oauth_account_id"],
            unique=False,
        )
        batch_op.create_foreign_key(
            "fk_creator_accounts_oauth_account_id",
            "kuaishou_oauth_accounts",
            ["oauth_account_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("creator_accounts", schema=None) as batch_op:
        batch_op.drop_constraint(
            "fk_creator_accounts_oauth_account_id",
            type_="foreignkey",
        )
        batch_op.drop_index("ix_creator_accounts_oauth_account_id")
        batch_op.drop_column("advertiser_id")
        batch_op.drop_column("oauth_account_id")
