"""Private media, ordered material catalogue, import leases and durable name allocations."""
import sqlalchemy as sa
from alembic import op

revision = "b942a1d3e781"
down_revision = "41d5be98c7a3"
branch_labels = None
depends_on = None

ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.create_table('clip_name_counters',
        sa.Column('spu_id', ID, nullable=False),
        sa.Column('name_key', sa.String(length=64), nullable=False),
        sa.Column('serial', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['spu_id'], ['brand_spus.id']),
        sa.PrimaryKeyConstraint('spu_id', 'name_key'),
        mysql_charset='utf8mb4',
        mysql_collate='utf8mb4_unicode_ci'
    )
    op.create_table('clip_assets',
        sa.Column('id', ID, autoincrement=True, nullable=False),
        sa.Column('source_key', sa.String(length=160), nullable=False),
        sa.Column('source_id', ID, nullable=False),
        sa.Column('spu_id', ID, nullable=False),
        sa.Column('revision_id', ID, nullable=False),
        sa.Column('created_by', ID, nullable=False),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('original', sa.Boolean(), nullable=False),
        sa.Column('start_frame', sa.Integer(), nullable=False),
        sa.Column('end_frame', sa.Integer(), nullable=False),
        sa.Column('first_shot', sa.Integer(), nullable=False),
        sa.Column('last_shot', sa.Integer(), nullable=False),
        sa.Column('duration_ms', sa.Integer(), nullable=False),
        sa.Column('slices', sa.JSON(), nullable=False),
        sa.Column('review_range', sa.JSON(), nullable=True),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('display_name', sa.Text(), nullable=False),
        sa.Column('name_key', sa.String(length=64), nullable=False),
        sa.Column('category', sa.String(length=80), nullable=False),
        sa.Column('subtype', sa.String(length=80), nullable=True),
        sa.Column('person', sa.String(length=64), nullable=True),
        sa.Column('family_key', sa.String(length=40), nullable=True),
        sa.Column('origin_key', sa.String(length=40), nullable=True),
        sa.Column('origin_candidates', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('deleted_at', sa.DateTime(), nullable=True),
        sa.Column('deleted_by', ID, nullable=True),
        sa.ForeignKeyConstraint(['created_by'], ['users.id']),
        sa.ForeignKeyConstraint(['revision_id'], ['clip_revisions.id']),
        sa.ForeignKeyConstraint(['source_id'], ['clip_sources.id']),
        sa.ForeignKeyConstraint(['spu_id'], ['brand_spus.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('source_key'),
        mysql_charset='utf8mb4',
        mysql_collate='utf8mb4_unicode_ci'
    )
    op.create_index('ix_asset_browse', 'clip_assets', ['spu_id', 'active', 'kind'], unique=False)
    op.create_index('ix_asset_origin', 'clip_assets', ['spu_id', 'origin_key'], unique=False)
    op.create_index('ix_asset_source', 'clip_assets', ['source_id', 'revision_id', 'active'], unique=False)
    op.create_index(op.f('ix_clip_assets_deleted_at'), 'clip_assets', ['deleted_at'], unique=False)
    op.create_index(op.f('ix_clip_assets_deleted_by'), 'clip_assets', ['deleted_by'], unique=False)
    op.create_table('clip_library_imports',
        sa.Column('id', ID, autoincrement=True, nullable=False),
        sa.Column('source_id', ID, nullable=False),
        sa.Column('revision_id', ID, nullable=False),
        sa.Column('fingerprint', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('attempt', sa.Integer(), nullable=False),
        sa.Column('lease_until', sa.DateTime(), nullable=True),
        sa.Column('progress', sa.Integer(), nullable=False),
        sa.Column('count', sa.Integer(), nullable=False),
        sa.Column('errors', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['revision_id'], ['clip_revisions.id']),
        sa.ForeignKeyConstraint(['source_id'], ['clip_sources.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('revision_id'),
        mysql_charset='utf8mb4',
        mysql_collate='utf8mb4_unicode_ci'
    )
    op.create_index(op.f('ix_clip_library_imports_source_id'), 'clip_library_imports', ['source_id'], unique=False)
    op.create_index('ix_library_pending', 'clip_library_imports', ['status', 'lease_until'], unique=False)
    op.create_table('clip_asset_actions',
        sa.Column('asset_id', ID, nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('action', sa.String(length=100), nullable=False),
        sa.Column('start_frame', sa.Integer(), nullable=False),
        sa.Column('end_frame', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['asset_id'], ['clip_assets.id']),
        sa.PrimaryKeyConstraint('asset_id', 'position'),
        mysql_charset='utf8mb4',
        mysql_collate='utf8mb4_unicode_ci'
    )
    op.create_index(op.f('ix_clip_asset_actions_action'), 'clip_asset_actions', ['action'], unique=False)
    op.create_table('clip_asset_members',
        sa.Column('parent_id', ID, nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('child_id', ID, nullable=False),
        sa.ForeignKeyConstraint(['child_id'], ['clip_assets.id']),
        sa.ForeignKeyConstraint(['parent_id'], ['clip_assets.id']),
        sa.PrimaryKeyConstraint('parent_id', 'position'),
        sa.UniqueConstraint('parent_id', 'child_id', name='uq_clip_member'),
        mysql_charset='utf8mb4',
        mysql_collate='utf8mb4_unicode_ci'
    )
    op.create_index(op.f('ix_clip_asset_members_child_id'), 'clip_asset_members', ['child_id'], unique=False)
    op.create_table('clip_asset_search_terms',
        sa.Column('asset_id', ID, nullable=False),
        sa.Column('term', sa.String(length=160), nullable=False),
        sa.ForeignKeyConstraint(['asset_id'], ['clip_assets.id']),
        sa.PrimaryKeyConstraint('asset_id', 'term'),
        mysql_charset='utf8mb4',
        mysql_collate='utf8mb4_unicode_ci'
    )
    op.create_index(op.f('ix_clip_asset_search_terms_term'), 'clip_asset_search_terms', ['term'], unique=False)
    op.create_table('clip_library_media',
        sa.Column('id', ID, autoincrement=True, nullable=False),
        sa.Column('source_id', ID, nullable=False),
        sa.Column('job_id', ID, nullable=True),
        sa.Column('storage_key', sa.String(length=300), nullable=False),
        sa.Column('stamp', sa.String(length=64), nullable=False),
        sa.Column('start_frame', sa.Integer(), nullable=False),
        sa.Column('end_frame', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['job_id'], ['clip_jobs.id']),
        sa.ForeignKeyConstraint(['source_id'], ['clip_sources.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('storage_key'),
        mysql_charset='utf8mb4',
        mysql_collate='utf8mb4_unicode_ci'
    )
    op.create_index(op.f('ix_clip_library_media_source_id'), 'clip_library_media', ['source_id'], unique=False)
    op.create_table('clip_name_allocations',
        sa.Column('asset_id', ID, nullable=False),
        sa.Column('name_key', sa.String(length=64), nullable=False),
        sa.Column('spu_id', ID, nullable=False),
        sa.Column('prefix', sa.String(length=240), nullable=False),
        sa.Column('serial', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['asset_id'], ['clip_assets.id']),
        sa.ForeignKeyConstraint(['spu_id'], ['brand_spus.id']),
        sa.PrimaryKeyConstraint('asset_id', 'name_key'),
        sa.UniqueConstraint('spu_id', 'name_key', 'serial', name='uq_clip_name_serial'),
        mysql_charset='utf8mb4',
        mysql_collate='utf8mb4_unicode_ci'
    )


def downgrade() -> None:
    op.drop_table("clip_name_allocations")
    op.drop_table("clip_library_media")
    op.drop_table("clip_asset_search_terms")
    op.drop_table("clip_asset_members")
    op.drop_table("clip_asset_actions")
    op.drop_table("clip_library_imports")
    op.drop_table("clip_assets")
    op.drop_table("clip_name_counters")
