"""Local source archives, resumable imports, immutable cut lists and durable work."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BigIntPK, BigIntType, MYSQL_TABLE_ARGS, SoftDeleteMixin, TimestampMixin


class ClipSource(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "clip_sources"
    __table_args__ = (
        UniqueConstraint("spu_id", "destination", "content_sha256", name="uq_clip_sources_destination"),
        Index("ix_clip_sources_brand_created", "brand_id", "created_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[BigIntPK]
    brand_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("brands.id"))
    spu_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("brand_spus.id"))
    created_by: Mapped[int] = mapped_column(BigIntType, ForeignKey("users.id"))
    original_name: Mapped[str] = mapped_column(String(255))
    content_sha256: Mapped[str] = mapped_column(String(64))
    destination: Mapped[str] = mapped_column(String(12), default="legacy", server_default="legacy")
    size_bytes: Mapped[int] = mapped_column(BigIntType)
    storage_key: Mapped[str] = mapped_column(String(180))
    stream_info: Mapped[dict | None] = mapped_column(JSON)
    work_key: Mapped[str | None] = mapped_column(String(180))
    # Only the source picker. Published assets and past movies still need this archive.
    removed_at: Mapped[datetime | None] = mapped_column(DateTime)
    version: Mapped[int] = mapped_column(Integer, default=0)


class ClipUpload(Base, TimestampMixin):
    __tablename__ = "clip_uploads"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    batch_id: Mapped[str] = mapped_column(String(64), index=True)
    destination: Mapped[str] = mapped_column(String(12), default="benchmark", server_default="benchmark")
    upload_key: Mapped[str] = mapped_column(String(32))
    brand_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("brands.id"))
    spu_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("brand_spus.id"))
    created_by: Mapped[int] = mapped_column(BigIntType, ForeignKey("users.id"))
    original_name: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(BigIntType)
    source_id: Mapped[int | None] = mapped_column(BigIntType, ForeignKey("clip_sources.id"), index=True)
    duplicate: Mapped[bool] = mapped_column(default=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class ClipRevision(Base, TimestampMixin):
    """Each save inserts a complete, immutable list of first-frame indices."""

    __tablename__ = "clip_revisions"
    __table_args__ = (
        UniqueConstraint("source_id", "version", name="uq_clip_revisions_source_version"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[BigIntPK]
    source_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_sources.id"))
    version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(20))
    cuts: Mapped[list[int]] = mapped_column(JSON)
    created_by: Mapped[int] = mapped_column(BigIntType, ForeignKey("users.id"))


class ClipGroupLabel(Base, TimestampMixin):
    """Explicit developer labels stay separate from inferred ranges and cut edits."""
    __tablename__ = "clip_group_labels"
    __table_args__ = (
        UniqueConstraint("source_id", "start_frame", "end_frame", name="uq_clip_group_range"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[BigIntPK]
    source_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_sources.id"))
    revision_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_revisions.id"))
    start_frame: Mapped[int] = mapped_column(Integer)
    end_frame: Mapped[int] = mapped_column(Integer)
    category: Mapped[str] = mapped_column(String(16))
    person: Mapped[str | None] = mapped_column(String(64))
    created_by: Mapped[int] = mapped_column(BigIntType, ForeignKey("users.id"))


class ClipJob(Base, TimestampMixin):
    __tablename__ = "clip_jobs"
    __table_args__ = (
        Index("ix_clip_jobs_status_id", "status", "id"),
        Index("ix_clip_jobs_source_kind", "source_id", "kind", "id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[BigIntPK]
    source_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_sources.id"))
    created_by: Mapped[int] = mapped_column(BigIntType, ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="queued")
    revision_id: Mapped[int | None] = mapped_column(BigIntType, ForeignKey("clip_revisions.id"))
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(500))
    result: Mapped[dict | None] = mapped_column(JSON)
