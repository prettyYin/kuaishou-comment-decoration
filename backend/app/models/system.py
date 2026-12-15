from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    MYSQL_TABLE_ARGS,
    Base,
    BigIntPK,
    BigIntType,
    SoftDeleteMixin,
    TimestampMixin,
    utcnow_naive,
)


class ExternalCredential(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "external_credentials"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    provider: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    encrypted_payload: Mapped[str] = mapped_column(Text, nullable=False)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)


class CredentialPoolItem(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "credential_pool_items"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    provider: Mapped[str] = mapped_column(String(50), index=True, nullable=False)
    label: Mapped[str] = mapped_column(String(100), nullable=False)
    public_identifier: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    encrypted_payload: Mapped[str] = mapped_column(Text, nullable=False)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    last_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, index=True, nullable=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)


class KuaishouOAuthAccount(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "kuaishou_oauth_accounts"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    account_name: Mapped[str] = mapped_column(String(100), nullable=False)
    brand_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("brands.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    encrypted_access_token: Mapped[str] = mapped_column(Text, nullable=False)
    encrypted_refresh_token: Mapped[str] = mapped_column(Text, nullable=False)
    access_token_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    refresh_token_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    advertiser_ids: Mapped[list[Any]] = mapped_column(JSON, default=list, nullable=False)
    advertiser_profiles: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSON, default=dict, nullable=True
    )
    primary_advertiser_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="valid", nullable=False)
    last_refreshed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_synced_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, index=True, nullable=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)


class SystemConfig(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "system_configs"
    __table_args__ = MYSQL_TABLE_ARGS

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
