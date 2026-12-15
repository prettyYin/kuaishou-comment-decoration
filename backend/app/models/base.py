from __future__ import annotations

from datetime import datetime, timezone
import time
from typing import Annotated, Any, Optional

from sqlalchemy import BigInteger, DateTime, Integer
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow_naive() -> datetime:
    """Return naive UTC datetime for consistent SQLite + MySQL DateTime storage."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


MYSQL_TABLE_ARGS = {
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_unicode_ci",
}

BigIntType = BigInteger().with_variant(Integer, "sqlite")

BigIntPK = Annotated[
    int,
    mapped_column(BigIntType, primary_key=True, autoincrement=True),
]

BigIntFK = Annotated[
    int,
    mapped_column(BigIntType),
]


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False
    )


class SoftDeleteMixin:
    deleted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, index=True, nullable=True
    )
    deleted_by: Mapped[Optional[int]] = mapped_column(
        BigIntType, index=True, nullable=True
    )


def mark_soft_deleted(
    obj: Any,
    operator_id: int | None,
    now: datetime | None = None,
) -> datetime:
    """Populate soft-delete and update audit fields on an ORM instance."""
    ts = now or utcnow_naive()
    obj.deleted_at = ts
    obj.deleted_by = operator_id
    if hasattr(obj, "updated_by"):
        obj.updated_by = operator_id
    if hasattr(obj, "updated_at"):
        obj.updated_at = ts
    return ts


def tombstone_unique_value(value: str, row_id: int, max_len: int) -> str:
    """Append a deletion suffix so soft-deleted rows release unique constraints."""
    suffix = f"__del_{row_id}_{int(time.time())}"
    keep_len = max(1, max_len - len(suffix))
    return f"{value[:keep_len]}{suffix}"[:max_len]
