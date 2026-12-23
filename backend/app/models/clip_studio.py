"""User locks, render reservations and independent attribution for generated movies."""
from datetime import datetime

from sqlalchemy import JSON, ForeignKey, Index, String, false
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BigIntType, MYSQL_TABLE_ARGS


class ClipLocks(Base):
    __tablename__ = "clip_locks"
    __table_args__ = MYSQL_TABLE_ARGS
    user_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("users.id"), primary_key=True)
    source_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_sources.id"), primary_key=True)
    version: Mapped[int]
    items: Mapped[list] = mapped_column(JSON)
    opening_unlocked: Mapped[bool] = mapped_column(default=False, server_default=false())


class ClipOutput(Base):
    __tablename__ = "clip_outputs"
    __table_args__ = (Index("ix_output_history", "user_id", "source_id"), MYSQL_TABLE_ARGS)
    job_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_jobs.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("users.id"))
    source_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_sources.id"))
    parent_id: Mapped[int | None] = mapped_column(BigIntType, ForeignKey("clip_jobs.id"))
    batch: Mapped[str] = mapped_column(String(32), index=True)
    reservation: Mapped[str | None] = mapped_column(String(64), unique=True)
    trial: Mapped[bool]
    submitted: Mapped[datetime]
    deleted_at: Mapped[datetime | None]
    filename: Mapped[str | None] = mapped_column(String(250), unique=True)
    estimate: Mapped[int] = mapped_column(BigIntType)
    details: Mapped[dict] = mapped_column(JSON)


class ClipOutputSerial(Base):
    __tablename__ = "clip_output_serials"
    __table_args__ = MYSQL_TABLE_ARGS
    prefix: Mapped[str] = mapped_column(String(240), primary_key=True)
    serial: Mapped[int]


class ClipPlacement(Base):
    __tablename__ = "clip_placements"
    __table_args__ = MYSQL_TABLE_ARGS
    output_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_outputs.job_id"), primary_key=True)
    start_frame: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_assets.id"), primary_key=True, index=True)
    details: Mapped[dict] = mapped_column(JSON)
