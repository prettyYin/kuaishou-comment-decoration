from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


LiveInputType = Literal["kuaishou_id", "profile_url", "live_url"]
LiveSourceType = Literal["dsp_authorized", "public_web"]
LiveRoomStatus = Literal["live", "offline", "unknown"]
ProbeHealth = Literal["ok", "error", "paused_auth"]
LiveNotifyEvents = Literal["both", "live_start", "live_end"]


class FeishuWebhookIn(BaseModel):
    id: Optional[int] = None
    name: str = Field(min_length=1, max_length=100)
    webhook_url: Optional[str] = Field(default=None, max_length=500)
    secret: Optional[str] = Field(default=None, max_length=255)
    is_active: bool = True


class FeishuWebhookOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    group_id: int
    name: str
    webhook_url_masked: str = ""
    has_secret: bool = False
    is_active: bool
    last_test_at: Optional[datetime] = None
    last_test_status: Optional[str] = None
    created_at: datetime


class FeishuGroupCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: Optional[str] = Field(default=None, max_length=255)
    is_active: bool = True
    brand_id: Optional[int] = None
    webhooks: list[FeishuWebhookIn] = Field(default_factory=list)


class FeishuGroupUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    description: Optional[str] = Field(default=None, max_length=255)
    is_active: Optional[bool] = None
    webhooks: Optional[list[FeishuWebhookIn]] = None


class FeishuGroupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: Optional[str] = None
    is_active: bool
    brand_id: Optional[int] = None
    brand_name: Optional[str] = None
    oauth_account_id: Optional[int] = None
    oauth_account_name: Optional[str] = None
    webhooks: list[FeishuWebhookOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class FeishuWebhookTestResponse(BaseModel):
    success: bool
    webhook_id: int
    status: str
    response_text: Optional[str] = None


class LiveRoomCreateRequest(BaseModel):
    input_raw: str = Field(min_length=1, max_length=500)
    anchor_name: Optional[str] = Field(default=None, max_length=128)
    source_type: LiveSourceType = "public_web"
    sandbase_fallback_enabled: bool = True
    sandbase_only: bool = False
    feishu_group_id: Optional[int] = None
    feishu_group_ids: list[int] = Field(default_factory=list)
    notify_events: LiveNotifyEvents = "both"
    debounce_threshold: Optional[int] = Field(default=None, ge=1, le=20)
    is_monitoring: bool = True
    brand_id: Optional[int] = None


class LiveRoomUpdateRequest(BaseModel):
    anchor_name: Optional[str] = Field(default=None, max_length=128)
    brand_id: Optional[int] = None
    live_url: Optional[str] = Field(default=None, max_length=500)
    source_type: Optional[LiveSourceType] = None
    sandbase_fallback_enabled: Optional[bool] = None
    sandbase_only: Optional[bool] = None
    feishu_group_id: Optional[int] = None
    feishu_group_ids: Optional[list[int]] = None
    notify_events: Optional[LiveNotifyEvents] = None
    debounce_threshold: Optional[int] = Field(default=None, ge=1, le=20)
    is_monitoring: Optional[bool] = None


class LiveRoomOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    input_raw: str
    input_type: str
    kuaishou_id: Optional[str] = None
    user_id: Optional[str] = None
    anchor_name: str
    avatar_url: Optional[str] = None
    live_url: str
    source_type: str
    sandbase_fallback_enabled: bool
    sandbase_only: bool
    feishu_group_id: Optional[int] = None
    feishu_group_ids: list[int] = Field(default_factory=list)
    feishu_group_name: Optional[str] = None
    notify_events: str = "both"
    brand_id: Optional[int] = None
    brand_name: Optional[str] = None
    oauth_account_id: Optional[int] = None
    oauth_account_name: Optional[str] = None
    is_monitoring: bool
    debounce_threshold: Optional[int] = None
    current_status: str
    probe_health: str
    pending_status: Optional[str] = None
    pending_count: int
    live_started_at: Optional[datetime] = None
    last_checked_at: Optional[datetime] = None
    last_error: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class LiveStatusLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    room_id: int
    event_type: str
    status: str
    source_used: str
    duration_seconds: Optional[int] = None
    detail: Optional[dict[str, Any]] = None
    created_at: datetime


class DspAuthorizedTalentOut(BaseModel):
    user_id: str
    user_name: str
    avatar_url: Optional[str] = None
    living: bool = False
    living_status: Optional[int] = None
    fans_count: Optional[int] = None
    auth_type: Optional[int] = None
    advertiser_id: Optional[str] = None
    oauth_account_id: Optional[int] = None
    oauth_account_name: Optional[str] = None
    brand_id: Optional[int] = None
    brand_name: Optional[str] = None
    oauth_account_id: Optional[int] = None
    oauth_account_name: Optional[str] = None
    already_monitored: bool = False


class DspTalentImportItem(BaseModel):
    user_id: str = Field(min_length=1, max_length=128)
    user_name: str = Field(min_length=1, max_length=128)
    avatar_url: Optional[str] = Field(default=None, max_length=500)
    brand_id: Optional[int] = None
    oauth_account_id: Optional[int] = None
    advertiser_id: Optional[str] = Field(default=None, max_length=64)
    living: Optional[bool] = None
    living_status: Optional[int] = None


class LiveRoomBatchImportDspRequest(BaseModel):
    brand_id: Optional[int] = None
    feishu_group_id: Optional[int] = None
    feishu_group_ids: list[int] = Field(default_factory=list)
    notify_events: LiveNotifyEvents = "both"
    debounce_threshold: Optional[int] = Field(default=None, ge=1, le=20)
    is_monitoring: bool = True
    talents: list[DspTalentImportItem] = Field(default_factory=list)


class LiveRoomBatchImportDspResponse(BaseModel):
    created: list[LiveRoomOut] = Field(default_factory=list)
    skipped_user_ids: list[str] = Field(default_factory=list)


class LiveRoomCheckAllResponse(BaseModel):
    checked: int
    live_count: int
    offline_count: int
    error_count: int


class LiveMonitorSettingsOut(BaseModel):
    dashboard_refresh_sec: int = 30
    monitor_interval_sec: int = 120


class LiveMonitorSettingsUpdateRequest(BaseModel):
    dashboard_refresh_sec: int = Field(ge=5, le=3600)


class LiveRoomBatchMonitorRequest(BaseModel):
    room_ids: list[int] = Field(min_length=1, max_length=200)
    is_monitoring: bool


class LiveRoomBatchMonitorResponse(BaseModel):
    updated_count: int
    is_monitoring: bool


class FeishuSendLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    group_id: Optional[int] = None
    group_name: Optional[str] = None
    webhook_id: Optional[int] = None
    webhook_name: Optional[str] = None
    room_id: Optional[int] = None
    anchor_name: Optional[str] = None
    event_type: str
    success: bool
    response_text: Optional[str] = None
    created_at: datetime
