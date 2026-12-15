from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

CredentialProvider = Literal[
    "kuaishou_open",
    "kuaishou_dsp_web",
    "sandbase",
    "yunyeka",
]


class CredentialStatusItem(BaseModel):
    provider: CredentialProvider
    label: str
    configured: bool
    masked_summary: dict[str, str] = Field(default_factory=dict)
    meta: dict[str, Any] = Field(default_factory=dict)
    updated_at: Optional[datetime] = None


class CredentialUpdateRequest(BaseModel):
    provider: CredentialProvider
    payload: dict[str, Any] = Field(default_factory=dict)
    meta: dict[str, Any] = Field(default_factory=dict)


class CredentialProviderPayloadRequest(BaseModel):
    payload: dict[str, Any] = Field(default_factory=dict)
    meta: dict[str, Any] = Field(default_factory=dict)


class CredentialPoolItemOut(BaseModel):
    id: int
    provider: str
    label: str
    public_identifier: Optional[str] = None
    masked_summary: dict[str, str] = Field(default_factory=dict)
    meta: dict[str, Any] = Field(default_factory=dict)
    sort_order: int = 0
    is_active: bool = True
    status: str
    last_checked_at: Optional[datetime] = None
    last_error: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class CredentialPoolListResponse(BaseModel):
    provider: str
    total: int
    items: list[CredentialPoolItemOut] = Field(default_factory=list)
    total_balance: Optional[str] = None


class CredentialPoolCreateRequest(BaseModel):
    label: Optional[str] = Field(default=None, max_length=100)
    payload: dict[str, Any] = Field(default_factory=dict)
    public_identifier: Optional[str] = Field(default=None, max_length=128)
    meta: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True


class CredentialPoolUpdateRequest(BaseModel):
    label: Optional[str] = Field(default=None, min_length=1, max_length=100)
    payload: Optional[dict[str, Any]] = None
    public_identifier: Optional[str] = Field(default=None, max_length=128)
    meta: Optional[dict[str, Any]] = None
    sort_order: Optional[int] = None
    is_active: Optional[bool] = None


class KuaishouOAuthExchangeRequest(BaseModel):
    app_id: Optional[int | str] = None
    secret: Optional[str] = None
    auth_code: str = Field(min_length=1)
    advertiser_id: Optional[int | str] = None


class KuaishouOAuthRefreshRequest(BaseModel):
    app_id: Optional[int | str] = None
    secret: Optional[str] = None
    refresh_token: Optional[str] = None


class KuaishouOAuthResponse(BaseModel):
    success: bool
    advertiser_id: Optional[str] = None
    token_expires_at: Optional[datetime] = None
    refresh_expires_at: Optional[datetime] = None
    meta: dict[str, Any] = Field(default_factory=dict)
    message: str


class KuaishouOAuthBindRequest(BaseModel):
    account_name: str = Field(min_length=1, max_length=100)
    brand_id: Optional[int] = None
    auth_code: str = Field(min_length=1)


class KuaishouOAuthUpdateRequest(BaseModel):
    account_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    brand_id: Optional[int] = None
    auth_code: Optional[str] = None


class KuaishouAdvertiserItem(BaseModel):
    advertiser_id: str
    advertiser_name: Optional[str] = None
    company_name: Optional[str] = None


class KuaishouOAuthAccountOut(BaseModel):
    id: int
    account_name: str
    brand_id: Optional[int] = None
    brand_name: Optional[str] = None
    advertiser_ids: list[str] = Field(default_factory=list)
    advertisers: list[KuaishouAdvertiserItem] = Field(default_factory=list)
    advertiser_count: int = 0
    primary_advertiser_id: Optional[str] = None
    status: str
    access_token_expires_at: Optional[datetime] = None
    refresh_token_expires_at: Optional[datetime] = None
    next_auto_refresh_at: Optional[datetime] = None
    last_refreshed_at: Optional[datetime] = None
    last_synced_at: Optional[datetime] = None
    last_error: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class WebQrStartRequest(BaseModel):
    label: Optional[str] = Field(default=None, max_length=100)
    target_item_id: Optional[int] = None
    brand_id: Optional[int] = None


class WebQrSessionStatusResponse(BaseModel):
    session_id: str
    provider: str
    label: str
    status: str
    qr_image_base64: Optional[str] = None
    saved_item_id: Optional[int] = None
    error: Optional[str] = None


class SystemConfigItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    value: Any
    description: Optional[str] = None
    updated_at: datetime


class SystemConfigsUpdateRequest(BaseModel):
    configs: dict[str, Any]


class SessionAlertConfigOut(BaseModel):
    enabled: bool = True
    feishu_group_ids: list[int] = Field(default_factory=list)


class SessionAlertConfigUpdateRequest(BaseModel):
    enabled: bool = True
    feishu_group_ids: list[int] = Field(default_factory=list)


class ClashProxyGroupItem(BaseModel):
    name: str
    type: str
    proxies: list[str] = Field(default_factory=list)
    now: Optional[str] = None


class ClashProxyNodeItem(BaseModel):
    name: str
    type: str


class SandbaseNetworkConfigOut(BaseModel):
    base_url: str
    custom_base_url: str = ""
    base_url_source: str
    proxy_url_masked: Optional[str] = None
    has_proxy: bool = False
    proxy_source: str
    effective_mode: str
    route_label: str
    clash_controller_url: Optional[str] = None
    has_clash_secret: bool = False
    agency_yaml_exists: bool = False
    selected_group: Optional[str] = None
    selected_node: Optional[str] = None
    clash_groups: list[ClashProxyGroupItem] = Field(default_factory=list)
    clash_nodes: list[ClashProxyNodeItem] = Field(default_factory=list)


class SandbaseNetworkConfigUpdateRequest(BaseModel):
    base_url: Optional[str] = Field(default=None, max_length=500)
    proxy_url: Optional[str] = Field(default=None, max_length=500)
    clear_proxy: bool = False


class SandbaseNetworkTestRequest(BaseModel):
    base_url: Optional[str] = Field(default=None, max_length=500)
    proxy_url: Optional[str] = Field(default=None, max_length=500)
    clear_proxy: bool = False


class SandbaseNetworkTestResponse(BaseModel):
    ok: bool
    reachable: bool
    status_code: Optional[int] = None
    latency_ms: int
    effective_base_url: str
    proxy_used: bool
    route_label: str
    message: str
    exit_ip: Optional[str] = None
    exit_location: Optional[str] = None
    is_mainland_cn: Optional[bool] = None


class SandbaseLocalProxyDetectResponse(BaseModel):
    found: bool
    proxy_url: Optional[str] = None
    controller_url: Optional[str] = None
    source: str
    message: str


class SandbaseAgencyImportResponse(BaseModel):
    ok: bool
    saved_path: str
    proxy_url_masked: Optional[str] = None
    controller_url: Optional[str] = None
    controller_reachable: bool = False
    groups: list[ClashProxyGroupItem] = Field(default_factory=list)
    nodes: list[ClashProxyNodeItem] = Field(default_factory=list)
    selected_group: Optional[str] = None
    selected_node: Optional[str] = None
    message: str


class SandbaseClashNodesResponse(BaseModel):
    controller_url: Optional[str] = None
    controller_reachable: bool = False
    groups: list[ClashProxyGroupItem] = Field(default_factory=list)
    nodes: list[ClashProxyNodeItem] = Field(default_factory=list)
    selected_group: Optional[str] = None
    selected_node: Optional[str] = None
    agency_yaml_exists: bool = False
    message: str


class SandbaseClashSelectNodeRequest(BaseModel):
    group_name: str = Field(..., min_length=1, max_length=200)
    node_name: str = Field(..., min_length=1, max_length=200)


class SandbaseClashSelectNodeResponse(BaseModel):
    ok: bool
    switched_live: bool
    group_name: str
    node_name: str
    message: str
