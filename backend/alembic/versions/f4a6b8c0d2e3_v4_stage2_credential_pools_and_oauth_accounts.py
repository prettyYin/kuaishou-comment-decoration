"""v4_stage2_credential_pools_and_oauth_accounts

Revision ID: f4a6b8c0d2e3
Revises: e3f5a7b9c1d2
Create Date: 2026-12-07 15:05:00.000000

"""
from __future__ import annotations

import json
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f4a6b8c0d2e3"
down_revision: Union[str, Sequence[str], None] = "e3f5a7b9c1d2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_POOL_PROVIDERS = ("sandbase", "yunyeka", "kuaishou_dsp_web", "kuaishou_live_web")


def _table_kwargs() -> dict[str, str]:
    return {
        "mysql_engine": "InnoDB",
        "mysql_charset": "utf8mb4",
        "mysql_collate": "utf8mb4_unicode_ci",
    }


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "credential_pool_items",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), autoincrement=True, nullable=False),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("public_identifier", sa.String(length=128), nullable=True),
        sa.Column("encrypted_payload", sa.Text(), nullable=False),
        sa.Column("meta", sa.JSON(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=sa.text("'active'")),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        **_table_kwargs(),
    )
    op.create_index(
        "ix_credential_pool_items_provider",
        "credential_pool_items",
        ["provider"],
        unique=False,
    )

    op.create_table(
        "kuaishou_oauth_accounts",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), autoincrement=True, nullable=False),
        sa.Column("account_name", sa.String(length=100), nullable=False),
        sa.Column("brand_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("encrypted_access_token", sa.Text(), nullable=False),
        sa.Column("encrypted_refresh_token", sa.Text(), nullable=False),
        sa.Column("access_token_expires_at", sa.DateTime(), nullable=True),
        sa.Column("refresh_token_expires_at", sa.DateTime(), nullable=True),
        sa.Column("advertiser_ids", sa.JSON(), nullable=False),
        sa.Column("primary_advertiser_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=sa.text("'valid'")),
        sa.Column("last_refreshed_at", sa.DateTime(), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["brand_id"], ["brands.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        **_table_kwargs(),
    )
    op.create_index(
        "ix_kuaishou_oauth_accounts_brand_id",
        "kuaishou_oauth_accounts",
        ["brand_id"],
        unique=False,
    )

    with op.batch_alter_table("packaging_orders", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "haichuang_credential_id",
                sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
                nullable=True,
            )
        )
        batch_op.create_foreign_key(
            "fk_packaging_orders_haichuang_credential_id",
            "credential_pool_items",
            ["haichuang_credential_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(
            "ix_packaging_orders_haichuang_credential_id",
            ["haichuang_credential_id"],
            unique=False,
        )

    # Migrate existing single credentials for pool providers when running online
    if not context.is_offline_mode():
        rows = bind.execute(
            sa.text(
                "SELECT provider, encrypted_payload, meta, updated_by, updated_at "
                "FROM external_credentials WHERE provider IN ('sandbase', 'yunyeka', 'kuaishou_dsp_web', 'kuaishou_live_web')"
            )
        ).fetchall()

        decrypt_fn = None
        try:
            from app.core.crypto import decrypt_json
            decrypt_fn = decrypt_json
        except Exception:
            decrypt_fn = None

        default_labels = {
            "sandbase": "SandBase 默认Key",
            "yunyeka": "嗨创默认账号",
            "kuaishou_dsp_web": "磁力金牛后台默认账号",
            "kuaishou_live_web": "快手直播探测默认账号",
        }

        for row in rows:
            provider, enc_payload, meta_raw, updated_by, updated_at = row
            meta_obj = {}
            if isinstance(meta_raw, dict):
                meta_obj = dict(meta_raw)
            elif isinstance(meta_raw, str) and meta_raw.strip():
                try:
                    meta_obj = json.loads(meta_raw)
                except Exception:
                    meta_obj = {}

            public_id = None
            if decrypt_fn is not None:
                try:
                    dec = decrypt_fn(enc_payload)
                    if isinstance(dec, dict):
                        if provider == "yunyeka":
                            tid = dec.get("tokenId") or dec.get("token_id") or dec.get("TokenID")
                            if tid:
                                public_id = str(tid).strip()
                        elif provider in ("kuaishou_dsp_web", "kuaishou_live_web"):
                            nick = meta_obj.get("nickname") or dec.get("nickname")
                            if nick:
                                public_id = str(nick).strip()
                except Exception:
                    pass

            bind.execute(
                sa.text(
                    "INSERT INTO credential_pool_items "
                    "(provider, label, public_identifier, encrypted_payload, meta, sort_order, is_active, status, created_by, created_at, updated_at) "
                    "VALUES (:provider, :label, :public_identifier, :encrypted_payload, :meta, 0, 1, 'active', :created_by, :created_at, :updated_at)"
                ),
                {
                    "provider": provider,
                    "label": default_labels.get(provider, provider),
                    "public_identifier": public_id,
                    "encrypted_payload": enc_payload,
                    "meta": json.dumps(meta_obj, ensure_ascii=False),
                    "created_by": updated_by,
                    "created_at": updated_at,
                    "updated_at": updated_at,
                },
            )


def downgrade() -> None:
    with op.batch_alter_table("packaging_orders", schema=None) as batch_op:
        batch_op.drop_index("ix_packaging_orders_haichuang_credential_id")
        batch_op.drop_constraint(
            "fk_packaging_orders_haichuang_credential_id", type_="foreignkey"
        )
        batch_op.drop_column("haichuang_credential_id")

    op.drop_index("ix_kuaishou_oauth_accounts_brand_id", table_name="kuaishou_oauth_accounts")
    op.drop_table("kuaishou_oauth_accounts")

    op.drop_index("ix_credential_pool_items_provider", table_name="credential_pool_items")
    op.drop_table("credential_pool_items")
