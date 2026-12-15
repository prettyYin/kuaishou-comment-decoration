from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class BrandBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    logo_text: Optional[str] = None
    accent_color: Optional[str] = None


class BrandSpuOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    brand_id: int
    name: str
    code: Optional[str] = None
    description: Optional[str] = None
    sort_order: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


class BrandSpuCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    code: Optional[str] = Field(default=None, max_length=64)
    description: Optional[str] = Field(default=None, max_length=255)
    sort_order: Optional[int] = None
    is_active: bool = True


class BrandSpuBatchImportRequest(BaseModel):
    text: Optional[str] = None
    lines: Optional[list[str]] = None


class BrandSpuBatchImportResponse(BaseModel):
    created: list[BrandSpuOut] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)


class BrandSpuUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    code: Optional[str] = Field(default=None, max_length=64)
    description: Optional[str] = Field(default=None, max_length=255)
    sort_order: Optional[int] = None
    is_active: Optional[bool] = None


class BrandOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    logo_text: Optional[str] = None
    accent_color: Optional[str] = None
    sort_order: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


class BrandTreeOut(BrandOut):
    spus: list[BrandSpuOut] = Field(default_factory=list)


class BrandCreateRequest(BaseModel):
    code: Optional[str] = Field(default=None, max_length=64)
    name: str = Field(min_length=1, max_length=100)
    logo_text: Optional[str] = Field(default=None, max_length=16)
    accent_color: Optional[str] = Field(default=None, max_length=32)
    sort_order: Optional[int] = None
    is_active: bool = True


class BrandUpdateRequest(BaseModel):
    code: Optional[str] = Field(default=None, max_length=64)
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    logo_text: Optional[str] = Field(default=None, max_length=16)
    accent_color: Optional[str] = Field(default=None, max_length=32)
    sort_order: Optional[int] = None
    is_active: Optional[bool] = None


class BrandReorderRequest(BaseModel):
    brand_ids: list[int] = Field(min_length=1)


class BrandSpuReorderRequest(BaseModel):
    spu_ids: list[int] = Field(min_length=1)
