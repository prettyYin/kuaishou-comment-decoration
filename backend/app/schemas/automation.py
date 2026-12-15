from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.packaging import (
    CommentReplyItemOut,
    CommentReplyTaskOut,
    PackagingModeOrderItem,
)

__all__ = [
    "CommentReplyItemOut",
    "CommentReplyTaskOut",
    "AutoPackagingRuleUpsertRequest",
    "AutoPackagingRuleToggleRequest",
    "AutoPackagingRuleOut",
    "AutoPackagingRunOut",
    "AutoPackagingDryRunItem",
    "AutoPackagingDryRunResponse",
]


class AutoPackagingRuleUpsertRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    brand_id: int
    oauth_account_ids: list[int] = Field(min_length=1, max_length=20)
    include_keywords: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    date_mode: Literal["recent_days", "fixed_range"] = "recent_days"
    recent_days: int = Field(default=7, ge=1, le=90)
    fixed_start_date: Optional[str] = Field(default=None, max_length=16)
    fixed_end_date: Optional[str] = Field(default=None, max_length=16)
    modes_config: list[PackagingModeOrderItem] = Field(min_length=1, max_length=10)
    auto_reply_enabled: bool = True
    interval_minutes: int = Field(default=30, ge=5, le=1440)
    max_materials_per_run: int = Field(default=10, ge=1, le=100)
    max_materials_per_day: int = Field(default=50, ge=1, le=500)
    min_balance_guard: Decimal = Field(default=Decimal("50.00"), ge=Decimal("0"))
    feishu_group_id: Optional[int] = None
    feishu_group_ids: list[int] = Field(default_factory=list)


class AutoPackagingRuleToggleRequest(BaseModel):
    enabled: bool


class AutoPackagingRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    brand_id: Optional[int] = None
    brand_name: Optional[str] = None
    oauth_account_ids: list[int] = Field(default_factory=list)
    include_keywords: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    date_mode: str
    recent_days: int
    fixed_start_date: Optional[str] = None
    fixed_end_date: Optional[str] = None
    modes_config: list[dict[str, Any]] = Field(default_factory=list)
    auto_reply_enabled: bool
    enabled: bool
    interval_minutes: int
    max_materials_per_run: int
    max_materials_per_day: int
    min_balance_guard: Decimal
    feishu_group_id: Optional[int] = None
    feishu_group_ids: list[int] = Field(default_factory=list)
    feishu_group_name: Optional[str] = None
    today_ordered_count: int = 0
    last_run_at: Optional[datetime] = None
    next_run_at: Optional[datetime] = None
    last_run_status: str
    last_error: Optional[str] = None
    created_by: Optional[int] = None
    created_at: datetime
    updated_at: datetime


class AutoPackagingRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    rule_id: int
    trigger_type: str
    status: str
    scanned_count: int
    matched_count: int
    skipped_packaged_count: int
    ordered_material_count: int
    created_order_count: int
    failed_order_count: int
    estimated_cost: Decimal
    balance_snapshot: Optional[Decimal] = None
    details: list[dict[str, Any]] = Field(default_factory=list)
    error_message: Optional[str] = None
    started_at: datetime
    finished_at: Optional[datetime] = None


class AutoPackagingDryRunItem(BaseModel):
    photo_id: str
    photo_name: Optional[str] = None
    advertiser_id: Optional[str] = None
    oauth_account_id: Optional[int] = None
    create_time: Optional[int] = None
    cover_url: Optional[str] = None
    already_in_ledger: bool = False


class AutoPackagingDryRunResponse(BaseModel):
    rule_id: int
    scanned_count: int
    skipped_packaged_count: int
    matched_count: int
    estimated_cost_per_material: Decimal
    total_estimated_cost: Decimal
    current_balance: Optional[Decimal] = None
    items: list[AutoPackagingDryRunItem] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
