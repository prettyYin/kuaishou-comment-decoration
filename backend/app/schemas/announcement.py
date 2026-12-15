from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class AnnouncementCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1, max_length=10000)
    category: Literal["announcement", "changelog"] = "announcement"
    version: Optional[str] = Field(default=None, max_length=40)
    is_pinned: bool = False


class AnnouncementUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    content: Optional[str] = Field(default=None, min_length=1, max_length=10000)
    category: Optional[Literal["announcement", "changelog"]] = None
    version: Optional[str] = Field(default=None, max_length=40)
    is_pinned: Optional[bool] = None


class AnnouncementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    content: str
    category: str
    version: Optional[str] = None
    is_pinned: bool
    is_read: bool = False
    created_by: Optional[int] = None
    created_at: datetime
    updated_at: datetime


class AnnouncementListResponse(BaseModel):
    items: list[AnnouncementOut]
    total: int
    unread_count: int


class AnnouncementUnreadResponse(BaseModel):
    unread_count: int
