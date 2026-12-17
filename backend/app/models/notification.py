from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    MYSQL_TABLE_ARGS,
    Base,
    BigIntPK,
    BigIntType,
    SoftDeleteMixin,
    utcnow_naive,
)


class InAppNotification(Base):
    __tablename__ = "in_app_notifications"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    category: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    level: Mapped[str] = mapped_column(String(20), default="info", nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    brand_id: Mapped[int | None] = mapped_column(
        BigIntType,
        ForeignKey("brands.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    user_id: Mapped[int | None] = mapped_column(
        BigIntType,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    rule_id: Mapped[int | None] = mapped_column(
        BigIntType,
        ForeignKey("auto_packaging_rules.id", ondelete="SET NULL"),
        nullable=True,
    )
    target_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    is_read: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, index=True
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, nullable=False, index=True
    )


class Announcement(Base, SoftDeleteMixin):
    __tablename__ = "announcements"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(
        String(32), default="announcement", nullable=False, index=True
    )  # announcement | changelog
    version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    is_pinned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by: Mapped[int | None] = mapped_column(
        BigIntType,
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    updated_by: Mapped[int | None] = mapped_column(
        BigIntType, nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, nullable=False, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False
    )


class AnnouncementRead(Base):
    __tablename__ = "announcement_reads"
    __table_args__ = (
        UniqueConstraint("announcement_id", "user_id", name="uq_announcement_reads_ann_user"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[BigIntPK]
    announcement_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey("announcements.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    read_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, nullable=False
    )


class InAppNotificationRead(Base):
    __tablename__ = "in_app_notification_reads"
    __table_args__ = (
        UniqueConstraint(
            "notification_id",
            "user_id",
            name="uq_in_app_notif_reads_notif_user",
        ),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[BigIntPK]
    notification_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey("in_app_notifications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    read_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, nullable=False
    )
