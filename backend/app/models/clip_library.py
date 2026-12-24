"""Local material catalogue. Origins describe relationships, never asset identity."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, Text, UniqueConstraint, func, select
from sqlalchemy.orm import Mapped, column_property, mapped_column

from app.models.base import BigIntPK, BigIntType, Base, MYSQL_TABLE_ARGS, SoftDeleteMixin, TimestampMixin
from app.models.clip_studio import ClipPlacement


class ClipLibraryImport(Base, TimestampMixin):
    """Reconcile all published inputs for one revision together, including late single shots."""
    __tablename__ = "clip_library_imports"
    __table_args__ = (Index("ix_library_pending", "status", "lease_until"), MYSQL_TABLE_ARGS)

    id: Mapped[BigIntPK]
    source_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_sources.id"), index=True)
    revision_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_revisions.id"), unique=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="queued")
    attempt: Mapped[int] = mapped_column(default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime)
    progress: Mapped[int] = mapped_column(default=0)
    count: Mapped[int] = mapped_column(default=0)
    errors: Mapped[list] = mapped_column(JSON, default=list)


class ClipLibraryMedia(Base, TimestampMixin):
    __tablename__ = "clip_library_media"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    source_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_sources.id"), index=True)
    job_id: Mapped[int | None] = mapped_column(BigIntType, ForeignKey("clip_jobs.id"))
    storage_key: Mapped[str] = mapped_column(String(300), unique=True)
    stamp: Mapped[str] = mapped_column(String(64))
    start_frame: Mapped[int]
    end_frame: Mapped[int]


class ClipOutputUsage(Base):
    """One credited placement in an exported movie, independent of download count."""
    __tablename__ = "clip_output_usages"
    __table_args__ = MYSQL_TABLE_ARGS

    output_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_jobs.id"), primary_key=True)
    start_frame: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_assets.id"), index=True)


class ClipAsset(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "clip_assets"
    __table_args__ = (
        Index("ix_asset_origin", "spu_id", "origin_key"),
        Index("ix_asset_source", "source_id", "revision_id", "active"),
        Index("ix_asset_browse", "spu_id", "active", "kind"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[BigIntPK] = mapped_column()
    source_key: Mapped[str] = mapped_column(String(160), unique=True)
    usage_count: Mapped[int] = column_property(
        select(func.count()).where(ClipOutputUsage.asset_id == id)
        .correlate_except(ClipOutputUsage).scalar_subquery()
        + select(func.count()).where(ClipPlacement.asset_id == id)
        .correlate_except(ClipPlacement).scalar_subquery()
    )
    source_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_sources.id"))
    spu_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("brand_spus.id"))
    revision_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_revisions.id"))
    created_by: Mapped[int] = mapped_column(BigIntType, ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(20))
    active: Mapped[bool] = mapped_column(default=True)
    original: Mapped[bool]
    start_frame: Mapped[int]
    end_frame: Mapped[int]
    first_shot: Mapped[int]
    last_shot: Mapped[int]
    duration_ms: Mapped[int]
    # Each ordered slice is [library_media.id, source start frame, source end frame].
    slices: Mapped[list] = mapped_column(JSON)
    review_range: Mapped[list | None] = mapped_column(JSON)
    name: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    name_key: Mapped[str] = mapped_column(String(64))
    category: Mapped[str] = mapped_column(String(80))
    subtype: Mapped[str | None] = mapped_column(String(80))
    # Approved use, constraints and exact reusable subranges. No user edits are training data.
    profile: Mapped[dict | None] = mapped_column(JSON)
    person: Mapped[str | None] = mapped_column(String(64))
    family_key: Mapped[str | None] = mapped_column(String(40))
    origin_key: Mapped[str | None] = mapped_column(String(40))
    origin_candidates: Mapped[list] = mapped_column(JSON, default=list)


class ClipAssetGroup(Base):
    __tablename__ = "clip_asset_groups"
    __table_args__ = (Index("ix_clip_group_assets", "group_name", "asset_id"), MYSQL_TABLE_ARGS)

    asset_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_assets.id"), primary_key=True)
    group_name: Mapped[str] = mapped_column(String(80), primary_key=True)


class ClipAssetMember(Base):
    __tablename__ = "clip_asset_members"
    __table_args__ = (UniqueConstraint("parent_id", "child_id", name="uq_clip_member"), MYSQL_TABLE_ARGS)

    parent_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_assets.id"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    child_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_assets.id"), index=True)


class ClipAssetAction(Base):
    __tablename__ = "clip_asset_actions"
    __table_args__ = MYSQL_TABLE_ARGS

    asset_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_assets.id"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    action: Mapped[str] = mapped_column(String(100), index=True)
    start_frame: Mapped[int]
    end_frame: Mapped[int]


class ClipAssetSearchTerm(Base):
    __tablename__ = "clip_asset_search_terms"
    __table_args__ = MYSQL_TABLE_ARGS

    asset_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_assets.id"), primary_key=True)
    term: Mapped[str] = mapped_column(String(160), primary_key=True, index=True)


class ClipNameCounter(Base):
    __tablename__ = "clip_name_counters"
    __table_args__ = MYSQL_TABLE_ARGS

    spu_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("brand_spus.id"), primary_key=True)
    name_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    serial: Mapped[int]


class ClipNameAllocation(Base):
    __tablename__ = "clip_name_allocations"
    __table_args__ = (
        UniqueConstraint("spu_id", "name_key", "serial", name="uq_clip_name_serial"),
        MYSQL_TABLE_ARGS,
    )

    asset_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_assets.id"), primary_key=True)
    name_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    spu_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("brand_spus.id"))
    prefix: Mapped[str] = mapped_column(String(240))
    serial: Mapped[int]
