from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


VisibilityAction = Literal["sync_and_delete", "delete_only", "hide", "restore"]


class CreatorAccountCreateRequest(BaseModel):
    label: str = Field(min_length=1, max_length=100)
    cookies: Any
    brand_id: Optional[int] = None
    oauth_account_id: Optional[int] = None
    advertiser_id: Optional[str] = Field(default=None, max_length=64)


class CreatorAccountUpdateRequest(BaseModel):
    label: Optional[str] = Field(default=None, min_length=1, max_length=100)
    cookies: Optional[Any] = None
    brand_id: Optional[int] = None
    oauth_account_id: Optional[int] = None
    advertiser_id: Optional[str] = Field(default=None, max_length=64)


class CreatorAccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    label: str
    kuaishou_uid: Optional[str] = None
    nickname: Optional[str] = None
    avatar_url: Optional[str] = None
    status: str
    brand_id: Optional[int] = None
    brand_name: Optional[str] = None
    oauth_account_id: Optional[int] = None
    oauth_account_name: Optional[str] = None
    advertiser_id: Optional[str] = None
    has_esp_cookie: bool = False
    last_checked_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class QrSessionCreateRequest(BaseModel):
    label: str = Field(default="快手创作者号", min_length=1, max_length=100)
    brand_id: Optional[int] = None
    oauth_account_id: Optional[int] = None
    advertiser_id: Optional[str] = Field(default=None, max_length=64)
    target_account_id: Optional[int] = None


class QrSessionCreateResponse(BaseModel):
    session_id: str
    qr_base64: str
    status: str = "pending"
    message: Optional[str] = None


class QrSessionPollResponse(BaseModel):
    session_id: str
    status: Literal["pending", "scanned", "success", "expired", "failed"]
    message: Optional[str] = None
    account: Optional[CreatorAccountOut] = None


class VisibilityEspVideoItem(BaseModel):
    photo_id: str
    photo_name: Optional[str] = None
    photo_tag: list[str] = Field(default_factory=list)
    cover_url: Optional[str] = None
    video_url: Optional[str] = None
    duration: Optional[str] = None
    create_time: Optional[int] = None
    photo_status: Optional[int] = None
    photo_source: Optional[str] = None
    work_id: Optional[str] = None
    advertiser_id: Optional[str] = None
    already_in_ledger: bool = False
    visibility_status: str = "unknown"


class VisibilityEspVideoListResponse(BaseModel):
    items: list[VisibilityEspVideoItem]
    total: int
    page_num: int
    page_size: int
    advertiser_id: Optional[str] = None
    oauth_account_id: Optional[int] = None


class VisibilityDeletePreviewRequest(BaseModel):
    creator_account_id: int
    photo_ids: list[str] = Field(min_length=1, max_length=50)


class VisibilityDeletePreviewItem(BaseModel):
    photo_id: str
    work_id: Optional[str] = None
    photo_name: Optional[str] = None
    cover_url: Optional[str] = None
    photo_source: Optional[str] = None
    photo_status: Optional[int] = None
    planned_action: Literal["sync_and_delete", "delete_only", "skip_deleted"]
    planned_label: str
    can_execute: bool = True
    note: Optional[str] = None


class VisibilityDeletePreviewResponse(BaseModel):
    creator_account_id: int
    creator_account_label: str
    account_status: str
    has_esp_sync_capability: bool
    total: int
    executable_count: int
    sync_and_delete_count: int
    delete_only_count: int
    skip_count: int
    items: list[VisibilityDeletePreviewItem]


class VisibilityBatchDeleteRequest(BaseModel):
    creator_account_id: int
    photo_ids: list[str] = Field(min_length=1, max_length=50)
    confirm_count: int = Field(ge=1, le=50)


class VisibilityBatchDeleteItemResult(BaseModel):
    photo_id: str
    work_id: Optional[str] = None
    action: str
    result_status: Literal["success", "skipped", "failed"]
    visibility_status: str
    step_detail: Optional[str] = None
    error_message: Optional[str] = None


class VisibilityBatchDeleteResponse(BaseModel):
    total: int
    success_count: int
    skipped_count: int
    failed_count: int
    results: list[VisibilityBatchDeleteItemResult]


class VisibilityLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    material_id: Optional[int] = None
    photo_id: str
    creator_account_id: Optional[int] = None
    creator_account_label: Optional[str] = None
    action: str
    result_status: str
    error_message: Optional[str] = None
    operator_id: Optional[int] = None
    created_by: Optional[int] = None
    operator_name: Optional[str] = None
    brand_id: Optional[int] = None
    brand_name: Optional[str] = None
    created_at: datetime


class PendingDeleteRecoveryItem(BaseModel):
    log_id: int
    photo_id: str
    creator_account_id: int
    creator_account_label: str
    account_active: bool
    action: str
    error_message: Optional[str] = None
    created_at: datetime


class PendingDeleteRecoveryResponse(BaseModel):
    total: int
    items: list[PendingDeleteRecoveryItem] = Field(default_factory=list)


class ConfirmDeleteRecoveryRequest(BaseModel):
    log_ids: list[int] = Field(min_length=1, max_length=50)
    dismiss: bool = False


class ConfirmDeleteRecoveryResponse(BaseModel):
    total: int
    success_count: int
    failed_count: int
    results: list[VisibilityBatchDeleteItemResult] = Field(default_factory=list)
