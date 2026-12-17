from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, Optional

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import (
    MYSQL_TABLE_ARGS,
    Base,
    BigIntPK,
    BigIntType,
    SoftDeleteMixin,
    TimestampMixin,
    utcnow_naive,
)

if TYPE_CHECKING:
    from app.models.auth import Brand
    from app.models.system import KuaishouOAuthAccount


class FeishuNotificationGroup(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "feishu_notification_groups"
    __table_args__ = (
        UniqueConstraint("brand_id", "name", name="uq_feishu_groups_brand_name"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[BigIntPK]
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    brand_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("brands.id", name="fk_feishu_groups_brand_id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)

    brand: Mapped[Optional["Brand"]] = relationship("Brand", lazy="selectin")
    webhooks: Mapped[list["FeishuWebhook"]] = relationship(
        "FeishuWebhook",
        back_populates="group",
        cascade="all, delete-orphan",
        lazy="selectin",
    )

    @property
    def brand_name(self) -> Optional[str]:
        return self.brand.name if self.brand is not None else None


class FeishuWebhook(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "feishu_webhooks"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    group_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey("feishu_notification_groups.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    webhook_url_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    secret_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_test_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_test_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)

    group: Mapped["FeishuNotificationGroup"] = relationship(
        "FeishuNotificationGroup", back_populates="webhooks"
    )


class LiveRoom(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "live_rooms"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    input_raw: Mapped[str] = mapped_column(String(500), nullable=False)
    input_type: Mapped[str] = mapped_column(String(32), nullable=False)
    kuaishou_id: Mapped[Optional[str]] = mapped_column(String(128), index=True, nullable=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(128), index=True, nullable=True)
    anchor_name: Mapped[str] = mapped_column(String(128), nullable=False)
    avatar_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    live_url: Mapped[str] = mapped_column(String(500), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), default="public_web", nullable=False)
    sandbase_fallback_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    sandbase_only: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    feishu_group_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("feishu_notification_groups.id", ondelete="SET NULL"),
        nullable=True,
    )
    feishu_group_ids_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    notify_events: Mapped[str] = mapped_column(String(32), default="both", nullable=False)
    is_monitoring: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    debounce_threshold: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    current_status: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    probe_health: Mapped[str] = mapped_column(String(16), default="ok", nullable=False)
    pending_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    pending_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    live_started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_offline_alert_session_key: Mapped[Optional[str]] = mapped_column(
        String(128), nullable=True
    )
    last_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    brand_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("brands.id", name="fk_live_rooms_brand_id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    oauth_account_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey(
            "kuaishou_oauth_accounts.id",
            name="fk_live_rooms_oauth_account_id",
            ondelete="SET NULL",
        ),
        index=True,
        nullable=True,
    )
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)

    brand: Mapped[Optional["Brand"]] = relationship("Brand", lazy="selectin")
    oauth_account: Mapped[Optional["KuaishouOAuthAccount"]] = relationship(
        "KuaishouOAuthAccount", lazy="selectin"
    )

    @property
    def brand_name(self) -> Optional[str]:
        return self.brand.name if self.brand is not None else None

    @property
    def oauth_account_name(self) -> Optional[str]:
        return self.oauth_account.account_name if self.oauth_account is not None else None


class LiveStatusLog(Base):
    __tablename__ = "live_status_logs"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    room_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey("live_rooms.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    source_used: Mapped[str] = mapped_column(String(32), nullable=False)
    duration_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    detail: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, index=True, nullable=False
    )


class FeishuSendLog(Base):
    __tablename__ = "feishu_send_logs"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    group_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("feishu_notification_groups.id", ondelete="SET NULL"),
        nullable=True,
    )
    webhook_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("feishu_webhooks.id", ondelete="SET NULL"),
        nullable=True,
    )
    room_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("live_rooms.id", ondelete="SET NULL"),
        nullable=True,
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False)
    response_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, index=True, nullable=False
    )
