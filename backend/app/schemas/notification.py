from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict


class InAppNotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    category: str
    level: str
    title: str
    content: str
    brand_id: Optional[int] = None
    rule_id: Optional[int] = None
    target_path: Optional[str] = None
    meta: Optional[dict[str, Any]] = None
    is_read: bool
    read_at: Optional[datetime] = None
    created_at: datetime


class InAppNotificationListResponse(BaseModel):
    items: list[InAppNotificationOut]
    total: int
    unread_count: int
    page: int
    page_size: int


class UnreadCountResponse(BaseModel):
    unread_count: int
