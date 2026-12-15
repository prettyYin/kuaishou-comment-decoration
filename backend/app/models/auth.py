from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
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


class Brand(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "brands"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    logo_text: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    accent_color: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)

    users: Mapped[list["User"]] = relationship(
        "User",
        secondary="user_brands",
        back_populates="brands",
    )
    spus: Mapped[list["BrandSpu"]] = relationship(
        "BrandSpu",
        back_populates="brand",
        cascade="all, delete-orphan",
    )


class UserBrand(Base):
    __tablename__ = "user_brands"
    __table_args__ = MYSQL_TABLE_ARGS

    user_id: Mapped[int] = mapped_column(
        BigIntType, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    brand_id: Mapped[int] = mapped_column(
        BigIntType, ForeignKey("brands.id", ondelete="CASCADE"), primary_key=True
    )


class BrandSpu(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "brand_spus"
    __table_args__ = (
        UniqueConstraint("brand_id", "name", name="uq_brand_spus_brand_name"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[BigIntPK]
    brand_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey("brands.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)

    brand: Mapped["Brand"] = relationship("Brand", back_populates="spus")


class UserRole(Base):
    __tablename__ = "user_roles"
    __table_args__ = MYSQL_TABLE_ARGS

    user_id: Mapped[int] = mapped_column(
        BigIntType, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role_id: Mapped[int] = mapped_column(
        BigIntType, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True
    )


class RolePermission(Base):
    __tablename__ = "role_permissions"
    __table_args__ = MYSQL_TABLE_ARGS

    role_id: Mapped[int] = mapped_column(
        BigIntType, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True
    )
    permission_id: Mapped[int] = mapped_column(
        BigIntType, ForeignKey("permissions.id", ondelete="CASCADE"), primary_key=True
    )


class User(Base, TimestampMixin):
    __tablename__ = "users"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    avatar_path: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, index=True, nullable=True)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    deleted_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)

    roles: Mapped[list["Role"]] = relationship(
        "Role",
        secondary="user_roles",
        back_populates="users",
        lazy="selectin",
    )
    brands: Mapped[list["Brand"]] = relationship(
        "Brand",
        secondary="user_brands",
        back_populates="users",
        lazy="selectin",
    )


class Role(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "roles"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_system: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)

    users: Mapped[list["User"]] = relationship(
        "User",
        secondary="user_roles",
        back_populates="roles",
        lazy="selectin",
    )
    permissions: Mapped[list["Permission"]] = relationship(
        "Permission",
        secondary="role_permissions",
        back_populates="roles",
        lazy="selectin",
    )


class Permission(Base):
    __tablename__ = "permissions"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    code: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    module: Mapped[str] = mapped_column(String(50), nullable=False)

    roles: Mapped[list["Role"]] = relationship(
        "Role",
        secondary="role_permissions",
        back_populates="permissions",
        lazy="selectin",
    )


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    user_id: Mapped[Optional[int]] = mapped_column(
        BigIntType, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    resource_type: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    resource_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    method: Mapped[str] = mapped_column(String(10), nullable=False)
    path: Mapped[str] = mapped_column(String(255), nullable=False)
    ip_address: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    request_summary: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    response_summary: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, index=True, nullable=False
    )
