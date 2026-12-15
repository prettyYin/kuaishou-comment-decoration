"""add_oauth_advertiser_profiles

Revision ID: a7b8c9d0e1f2
Revises: f4a6b8c0d2e3
Create Date: 2026-12-07 16:42:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "a7b8c9d0e1f2"
down_revision: Union[str, Sequence[str], None] = "f4a6b8c0d2e3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("kuaishou_oauth_accounts", schema=None) as batch_op:
        batch_op.add_column(sa.Column("advertiser_profiles", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("kuaishou_oauth_accounts", schema=None) as batch_op:
        batch_op.drop_column("advertiser_profiles")
