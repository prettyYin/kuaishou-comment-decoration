from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, StrictInt, field_validator

ClipStatus = Literal["queued", "processing", "ready", "failed"]


class ClipUploadIn(BaseModel):
    brand_id: int = Field(gt=0)
    spu_id: int = Field(gt=0)
    filename: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(gt=0, lt=2**63)
    batch_id: str = Field(min_length=1, max_length=64)

    @field_validator("filename")
    @classmethod
    def filename_only(cls, value: str) -> str:
        value = value.strip()
        if value in {"", ".", ".."} or any(c in value for c in "/\\:\x00\r\n"):
            raise ValueError("请使用有效文件名")
        return value


class ClipUploadOut(BaseModel):
    upload_id: int
    chunk_size: int
    received: list[int]


class ClipUploaded(BaseModel):
    source_id: int
    duplicate: bool


class ClipSourceOut(BaseModel):
    id: int
    brand_id: int
    spu_id: int
    brand_name: str
    spu_name: str
    original_name: str
    size_bytes: int
    created_at: datetime
    created_by: int
    creator_name: str
    status: ClipStatus
    progress: int
    error: str | None
    duration_ms: int = 0
    frame_count: int = 0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    has_audio: bool = False
    segment_count: int
    confirmed: bool


class ClipList(BaseModel):
    items: list[ClipSourceOut]
    total: int


class ClipBatch(BaseModel):
    id: str
    created_at: datetime
    count: int


class ClipCreator(BaseModel):
    id: int
    name: str


class ClipFilters(BaseModel):
    creators: list[ClipCreator]
    batches: list[ClipBatch]


class ClipDetail(ClipSourceOut):
    engine: str
    frame_times_ms: list[float]
    cuts: list[int]
    original_cuts: list[int]
    confirmed_cuts: list[int] | None
    version: int


class ClipExportIn(BaseModel):
    version: StrictInt = Field(ge=0)


class ClipCutsIn(ClipExportIn):
    cuts: list[StrictInt]
    confirm: bool


class ClipExportOut(BaseModel):
    id: int
    status: ClipStatus
    progress: int
    error: str | None
