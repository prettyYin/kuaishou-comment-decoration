from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import DateTime, ForeignKey, String, Text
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


class CreatorAccount(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "creator_accounts"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    label: Mapped[str] = mapped_column(String(100), nullable=False)
    kuaishou_uid: Mapped[Optional[str]] = mapped_column(String(128), index=True, nullable=True)
    nickname: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    avatar_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    encrypted_cookies: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    last_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, index=True, nullable=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    brand_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("brands.id", name="fk_creator_accounts_brand_id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    oauth_account_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey(
            "kuaishou_oauth_accounts.id",
            name="fk_creator_accounts_oauth_account_id",
            ondelete="SET NULL",
        ),
        index=True,
        nullable=True,
    )
    advertiser_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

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


class VisibilityLog(Base):
    __tablename__ = "visibility_logs"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    material_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("materials.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    photo_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    creator_account_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("creator_accounts.id", ondelete="SET NULL"),
        nullable=True,
    )
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    result_status: Mapped[str] = mapped_column(String(32), nullable=False)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    operator_id: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True)
    brand_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("brands.id", name="fk_visibility_logs_brand_id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, index=True, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False
    )

    brand: Mapped[Optional["Brand"]] = relationship("Brand", lazy="selectin")
    creator_account: Mapped[Optional["CreatorAccount"]] = relationship(
        "CreatorAccount", lazy="selectin"
    )

    @property
    def brand_name(self) -> Optional[str]:
        return self.brand.name if self.brand is not None else None

    @property
    def creator_account_label(self) -> Optional[str]:
        return self.creator_account.label if self.creator_account is not None else None
