"""v3_stage1_acceptance_refinements

Revision ID: e3f5a7b9c1d2
Revises: d2e4f6a8b0c1
Create Date: 2026-12-06 02:50:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e3f5a7b9c1d2'
down_revision: Union[str, Sequence[str], None] = 'd2e4f6a8b0c1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()

    # 1. Add user password-reset and soft-delete columns
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('must_change_password', sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(
            sa.Column('is_deleted', sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(sa.Column('deleted_at', sa.DateTime(), nullable=True))

    if context.is_offline_mode():
        op.execute(sa.text("UPDATE brands SET code = 'CENSTO' WHERE code = 'sanzitang'"))
        op.execute(sa.text("UPDATE brands SET code = 'CREATOR' WHERE code = 'zaowuzhe'"))
        op.execute(
            sa.text(
                "UPDATE roles SET code = 'operation_specialist', name = '运营专员' WHERE code = 'operator'"
            )
        )
        op.execute(sa.text("UPDATE roles SET name = '运营专员' WHERE code = 'operation_specialist'"))
        return

    # 2. Historical brand code migration (sanzitang -> CENSTO, zaowuzhe -> CREATOR)
    has_sanzitang = bind.execute(
        sa.text("SELECT id FROM brands WHERE code = 'sanzitang' LIMIT 1")
    ).scalar()
    has_censto = bind.execute(
        sa.text("SELECT id FROM brands WHERE LOWER(code) = 'censto' LIMIT 1")
    ).scalar()
    if has_sanzitang is not None and has_censto is None:
        bind.execute(sa.text("UPDATE brands SET code = 'CENSTO' WHERE code = 'sanzitang'"))

    has_zaowuzhe = bind.execute(
        sa.text("SELECT id FROM brands WHERE code = 'zaowuzhe' LIMIT 1")
    ).scalar()
    has_creator = bind.execute(
        sa.text("SELECT id FROM brands WHERE LOWER(code) = 'creator' LIMIT 1")
    ).scalar()
    if has_zaowuzhe is not None and has_creator is None:
        bind.execute(sa.text("UPDATE brands SET code = 'CREATOR' WHERE code = 'zaowuzhe'"))

    # 3. Historical role migration (operator -> operation_specialist / 运营专员)
    has_operator = bind.execute(
        sa.text("SELECT id FROM roles WHERE code = 'operator' LIMIT 1")
    ).scalar()
    has_specialist = bind.execute(
        sa.text("SELECT id FROM roles WHERE code = 'operation_specialist' LIMIT 1")
    ).scalar()
    if has_operator is not None and has_specialist is None:
        bind.execute(
            sa.text(
                "UPDATE roles SET code = 'operation_specialist', name = :name WHERE code = 'operator'"
            ),
            {'name': '运营专员'},
        )
    bind.execute(
        sa.text("UPDATE roles SET name = :name WHERE code = 'operation_specialist'"),
        {'name': '运营专员'},
    )


def downgrade() -> None:
    bind = op.get_bind()

    if context.is_offline_mode():
        op.execute(
            sa.text(
                "UPDATE roles SET code = 'operator', name = '运营操作员' WHERE code = 'operation_specialist'"
            )
        )
        op.execute(sa.text("UPDATE brands SET code = 'sanzitang' WHERE code = 'CENSTO'"))
        op.execute(sa.text("UPDATE brands SET code = 'zaowuzhe' WHERE code = 'CREATOR'"))
    else:
        # 1. Revert role code/name
        has_specialist = bind.execute(
            sa.text("SELECT id FROM roles WHERE code = 'operation_specialist' LIMIT 1")
        ).scalar()
        has_operator = bind.execute(
            sa.text("SELECT id FROM roles WHERE code = 'operator' LIMIT 1")
        ).scalar()
        if has_specialist is not None and has_operator is None:
            bind.execute(
                sa.text(
                    "UPDATE roles SET code = 'operator', name = :name WHERE code = 'operation_specialist'"
                ),
                {'name': '运营操作员'},
            )

        # 2. Revert brand codes
        has_censto = bind.execute(
            sa.text("SELECT id FROM brands WHERE code = 'CENSTO' LIMIT 1")
        ).scalar()
        has_sanzitang = bind.execute(
            sa.text("SELECT id FROM brands WHERE LOWER(code) = 'sanzitang' LIMIT 1")
        ).scalar()
        if has_censto is not None and has_sanzitang is None:
            bind.execute(sa.text("UPDATE brands SET code = 'sanzitang' WHERE code = 'CENSTO'"))

        has_creator = bind.execute(
            sa.text("SELECT id FROM brands WHERE code = 'CREATOR' LIMIT 1")
        ).scalar()
        has_zaowuzhe = bind.execute(
            sa.text("SELECT id FROM brands WHERE LOWER(code) = 'zaowuzhe' LIMIT 1")
        ).scalar()
        if has_creator is not None and has_zaowuzhe is None:
            bind.execute(sa.text("UPDATE brands SET code = 'zaowuzhe' WHERE code = 'CREATOR'"))

    # 3. Drop added user columns
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('deleted_at')
        batch_op.drop_column('is_deleted')
        batch_op.drop_column('must_change_password')
