"""v2_brands_spus_and_isolation

Revision ID: d2e4f6a8b0c1
Revises: c1bc438d4d25
Create Date: 2026-12-05 22:00:00.000000

"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd2e4f6a8b0c1'
down_revision: Union[str, Sequence[str], None] = 'c1bc438d4d25'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BIGINT_TYPE = sa.BigInteger().with_variant(sa.Integer(), 'sqlite')
UQ_NAMING_CONVENTION = {
    'uq': 'uq_%(table_name)s_%(column_0_name)s',
}


def _find_name_unique_constraints(inspector: sa.Inspector, table_name: str) -> list[str]:
    names: list[str] = []
    for uq in inspector.get_unique_constraints(table_name):
        cols = uq.get('column_names') or []
        if list(cols) == ['name']:
            names.append(uq.get('name') or f'uq_{table_name}_name')
    return names


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == 'sqlite'
    inspector = sa.inspect(bind)

    # 1. Create new multi-brand & SPU tables
    op.create_table(
        'brands',
        sa.Column('id', BIGINT_TYPE, autoincrement=True, nullable=False),
        sa.Column('code', sa.String(length=64), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('logo_text', sa.String(length=16), nullable=True),
        sa.Column('accent_color', sa.String(length=32), nullable=True),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name'),
        mysql_charset='utf8mb4',
        mysql_collate='utf8mb4_unicode_ci',
    )
    with op.batch_alter_table('brands', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_brands_code'), ['code'], unique=True)

    op.create_table(
        'user_brands',
        sa.Column('user_id', BIGINT_TYPE, nullable=False),
        sa.Column('brand_id', BIGINT_TYPE, nullable=False),
        sa.ForeignKeyConstraint(['brand_id'], ['brands.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id', 'brand_id'),
        mysql_charset='utf8mb4',
        mysql_collate='utf8mb4_unicode_ci',
    )

    op.create_table(
        'brand_spus',
        sa.Column('id', BIGINT_TYPE, autoincrement=True, nullable=False),
        sa.Column('brand_id', BIGINT_TYPE, nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('code', sa.String(length=64), nullable=True),
        sa.Column('description', sa.String(length=255), nullable=True),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['brand_id'], ['brands.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('brand_id', 'name', name='uq_brand_spus_brand_name'),
        mysql_charset='utf8mb4',
        mysql_collate='utf8mb4_unicode_ci',
    )
    with op.batch_alter_table('brand_spus', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_brand_spus_brand_id'), ['brand_id'], unique=False)

    # 2. Add brand_id (+ spu_id on materials, comment_groups) and swap unique constraints
    with op.batch_alter_table('materials', schema=None) as batch_op:
        batch_op.add_column(sa.Column('brand_id', BIGINT_TYPE, nullable=True))
        batch_op.add_column(sa.Column('spu_id', BIGINT_TYPE, nullable=True))
        batch_op.create_index(batch_op.f('ix_materials_brand_id'), ['brand_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_materials_spu_id'), ['spu_id'], unique=False)
        batch_op.create_foreign_key(
            'fk_materials_brand_id', 'brands', ['brand_id'], ['id'], ondelete='SET NULL'
        )
        batch_op.create_foreign_key(
            'fk_materials_spu_id', 'brand_spus', ['spu_id'], ['id'], ondelete='SET NULL'
        )

    with op.batch_alter_table('packaging_orders', schema=None) as batch_op:
        batch_op.add_column(sa.Column('brand_id', BIGINT_TYPE, nullable=True))
        batch_op.create_index(
            batch_op.f('ix_packaging_orders_brand_id'), ['brand_id'], unique=False
        )
        batch_op.create_foreign_key(
            'fk_packaging_orders_brand_id', 'brands', ['brand_id'], ['id'], ondelete='SET NULL'
        )

    cg_name_uqs = _find_name_unique_constraints(inspector, 'comment_groups')
    cg_batch_kwargs = {'naming_convention': UQ_NAMING_CONVENTION} if is_sqlite else {}
    with op.batch_alter_table('comment_groups', schema=None, **cg_batch_kwargs) as batch_op:
        for uq_name in cg_name_uqs:
            batch_op.drop_constraint(uq_name, type_='unique')
        batch_op.add_column(sa.Column('brand_id', BIGINT_TYPE, nullable=True))
        batch_op.add_column(sa.Column('spu_id', BIGINT_TYPE, nullable=True))
        batch_op.create_index(
            batch_op.f('ix_comment_groups_brand_id'), ['brand_id'], unique=False
        )
        batch_op.create_index(
            batch_op.f('ix_comment_groups_spu_id'), ['spu_id'], unique=False
        )
        batch_op.create_foreign_key(
            'fk_comment_groups_brand_id', 'brands', ['brand_id'], ['id'], ondelete='SET NULL'
        )
        batch_op.create_foreign_key(
            'fk_comment_groups_spu_id', 'brand_spus', ['spu_id'], ['id'], ondelete='SET NULL'
        )
        batch_op.create_unique_constraint('uq_comment_groups_brand_name', ['brand_id', 'name'])

    with op.batch_alter_table('live_rooms', schema=None) as batch_op:
        batch_op.add_column(sa.Column('brand_id', BIGINT_TYPE, nullable=True))
        batch_op.create_index(batch_op.f('ix_live_rooms_brand_id'), ['brand_id'], unique=False)
        batch_op.create_foreign_key(
            'fk_live_rooms_brand_id', 'brands', ['brand_id'], ['id'], ondelete='SET NULL'
        )

    fg_name_uqs = _find_name_unique_constraints(inspector, 'feishu_notification_groups')
    fg_batch_kwargs = {'naming_convention': UQ_NAMING_CONVENTION} if is_sqlite else {}
    with op.batch_alter_table(
        'feishu_notification_groups', schema=None, **fg_batch_kwargs
    ) as batch_op:
        for uq_name in fg_name_uqs:
            batch_op.drop_constraint(uq_name, type_='unique')
        batch_op.add_column(sa.Column('brand_id', BIGINT_TYPE, nullable=True))
        batch_op.create_index(
            batch_op.f('ix_feishu_notification_groups_brand_id'), ['brand_id'], unique=False
        )
        batch_op.create_foreign_key(
            'fk_feishu_groups_brand_id', 'brands', ['brand_id'], ['id'], ondelete='SET NULL'
        )
        batch_op.create_unique_constraint('uq_feishu_groups_brand_name', ['brand_id', 'name'])

    with op.batch_alter_table('creator_accounts', schema=None) as batch_op:
        batch_op.add_column(sa.Column('brand_id', BIGINT_TYPE, nullable=True))
        batch_op.create_index(
            batch_op.f('ix_creator_accounts_brand_id'), ['brand_id'], unique=False
        )
        batch_op.create_foreign_key(
            'fk_creator_accounts_brand_id', 'brands', ['brand_id'], ['id'], ondelete='SET NULL'
        )

    with op.batch_alter_table('visibility_logs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('brand_id', BIGINT_TYPE, nullable=True))
        batch_op.create_index(
            batch_op.f('ix_visibility_logs_brand_id'), ['brand_id'], unique=False
        )
        batch_op.create_foreign_key(
            'fk_visibility_logs_brand_id', 'brands', ['brand_id'], ['id'], ondelete='SET NULL'
        )

    # 3. Backfill historical records with NULL brand_id to the first brand (creating sanzitang if absent)
    first_brand_id = bind.execute(
        sa.text('SELECT id FROM brands ORDER BY id ASC LIMIT 1')
    ).scalar()
    if first_brand_id is None:
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        bind.execute(
            sa.text(
                'INSERT INTO brands '
                '(code, name, logo_text, accent_color, sort_order, is_active, created_at, updated_at) '
                'VALUES (:code, :name, :logo_text, :accent_color, :sort_order, :is_active, :created_at, :updated_at)'
            ),
            {
                'code': 'sanzitang',
                'name': '三资堂',
                'logo_text': '三',
                'accent_color': '#f43f5e',
                'sort_order': 1,
                'is_active': True,
                'created_at': now_utc,
                'updated_at': now_utc,
            },
        )
        first_brand_id = bind.execute(
            sa.text("SELECT id FROM brands WHERE code = 'sanzitang' LIMIT 1")
        ).scalar()

    if first_brand_id is not None:
        for table_name in (
            'materials',
            'packaging_orders',
            'comment_groups',
            'live_rooms',
            'feishu_notification_groups',
            'creator_accounts',
            'visibility_logs',
        ):
            bind.execute(
                sa.text(f'UPDATE {table_name} SET brand_id = :bid WHERE brand_id IS NULL'),
                {'bid': first_brand_id},
            )


def downgrade() -> None:
    with op.batch_alter_table('visibility_logs', schema=None) as batch_op:
        batch_op.drop_constraint('fk_visibility_logs_brand_id', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_visibility_logs_brand_id'))
        batch_op.drop_column('brand_id')

    with op.batch_alter_table('creator_accounts', schema=None) as batch_op:
        batch_op.drop_constraint('fk_creator_accounts_brand_id', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_creator_accounts_brand_id'))
        batch_op.drop_column('brand_id')

    with op.batch_alter_table('feishu_notification_groups', schema=None) as batch_op:
        batch_op.drop_constraint('uq_feishu_groups_brand_name', type_='unique')
        batch_op.drop_constraint('fk_feishu_groups_brand_id', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_feishu_notification_groups_brand_id'))
        batch_op.drop_column('brand_id')
        batch_op.create_unique_constraint('uq_feishu_notification_groups_name', ['name'])

    with op.batch_alter_table('live_rooms', schema=None) as batch_op:
        batch_op.drop_constraint('fk_live_rooms_brand_id', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_live_rooms_brand_id'))
        batch_op.drop_column('brand_id')

    with op.batch_alter_table('comment_groups', schema=None) as batch_op:
        batch_op.drop_constraint('uq_comment_groups_brand_name', type_='unique')
        batch_op.drop_constraint('fk_comment_groups_spu_id', type_='foreignkey')
        batch_op.drop_constraint('fk_comment_groups_brand_id', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_comment_groups_spu_id'))
        batch_op.drop_index(batch_op.f('ix_comment_groups_brand_id'))
        batch_op.drop_column('spu_id')
        batch_op.drop_column('brand_id')
        batch_op.create_unique_constraint('uq_comment_groups_name', ['name'])

    with op.batch_alter_table('packaging_orders', schema=None) as batch_op:
        batch_op.drop_constraint('fk_packaging_orders_brand_id', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_packaging_orders_brand_id'))
        batch_op.drop_column('brand_id')

    with op.batch_alter_table('materials', schema=None) as batch_op:
        batch_op.drop_constraint('fk_materials_spu_id', type_='foreignkey')
        batch_op.drop_constraint('fk_materials_brand_id', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_materials_spu_id'))
        batch_op.drop_index(batch_op.f('ix_materials_brand_id'))
        batch_op.drop_column('spu_id')
        batch_op.drop_column('brand_id')

    with op.batch_alter_table('brand_spus', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_brand_spus_brand_id'))
    op.drop_table('brand_spus')

    op.drop_table('user_brands')

    with op.batch_alter_table('brands', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_brands_code'))
    op.drop_table('brands')
