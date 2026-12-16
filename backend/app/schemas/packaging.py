from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


PackageType = Literal["crude", "refined"]


class MaterialOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    photo_id: str
    advertiser_id: Optional[str] = None
    photo_name: Optional[str] = None
    photo_tag: Optional[list[str]] = None
    cover_url: Optional[str] = None
    video_url: Optional[str] = None
    short_url: Optional[str] = None
    share_text: Optional[str] = None
    short_url_fetched_at: Optional[datetime] = None
    is_packaged: bool
    package_count: int
    order_total_count: int = 0
    order_success_count: int = 0
    order_processing_count: int = 0
    order_failed_count: int = 0
    packaging_kind_totals: dict[str, int] = Field(default_factory=dict)
    completed_kind_totals: dict[str, int] = Field(default_factory=dict)
    rename_status: str
    rename_tier_used: Optional[str] = None
    rename_error: Optional[str] = None
    renamed_at: Optional[datetime] = None
    visibility_status: str
    visibility_updated_at: Optional[datetime] = None
    metrics_snapshot: Optional[dict[str, Any]] = None
    metrics_updated_at: Optional[datetime] = None
    creator_account_id: Optional[int] = None
    created_by: Optional[int] = None
    brand_id: Optional[int] = None
    spu_id: Optional[int] = None
    oauth_account_id: Optional[int] = None
    brand_name: Optional[str] = None
    spu_name: Optional[str] = None
    oauth_account_name: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class MaterialBatchLookupRequest(BaseModel):
    photo_ids: list[str] = Field(min_length=1, max_length=200)
    advertiser_id: Optional[str] = None
    force_refresh: bool = False
    brand_id: Optional[int] = None
    spu_id: Optional[int] = None
    oauth_account_id: Optional[int] = None


class MaterialUpdateRequest(BaseModel):
    brand_id: Optional[int] = None
    spu_id: Optional[int] = None
    oauth_account_id: Optional[int] = None


class MaterialBatchLookupResponse(BaseModel):
    items: list[MaterialOut]
    total: int
    cached_count: int
    fetched_count: int
    errors: dict[str, str] = Field(default_factory=dict)


class OAuthAccountOption(BaseModel):
    id: int
    account_name: str
    brand_id: Optional[int] = None
    brand_name: Optional[str] = None
    primary_advertiser_id: Optional[str] = None
    advertiser_count: int = 0
    status: str = "valid"


class MaterialPreviewLookupRequest(BaseModel):
    photo_ids: list[str] = Field(min_length=1, max_length=200)
    brand_id: int
    oauth_account_id: int


class MaterialPreviewItem(BaseModel):
    photo_id: str
    found_in_esp: bool = False
    photo_name: Optional[str] = None
    photo_tag: list[str] = Field(default_factory=list)
    duration: Optional[str] = None
    cover_url: Optional[str] = None
    video_url: Optional[str] = None
    create_time: Optional[int] = None
    is_packaged: bool = False
    already_in_ledger: bool = False
    has_short_url: bool = False
    advertiser_id: Optional[str] = None
    oauth_account_id: Optional[int] = None


class MaterialPreviewLookupResponse(BaseModel):
    items: list[MaterialPreviewItem]
    total: int


class EspAdvertiserOption(BaseModel):
    advertiser_id: str
    advertiser_name: Optional[str] = None
    oauth_account_id: int
    oauth_account_name: str
    brand_id: Optional[int] = None


class EspVideoLibraryItem(BaseModel):
    photo_id: str
    photo_name: Optional[str] = None
    photo_tag: list[str] = Field(default_factory=list)
    cover_url: Optional[str] = None
    duration: Optional[str] = None
    create_time: Optional[int] = None
    photo_status: Optional[int] = None
    advertiser_id: str
    already_in_ledger: bool = False


class EspVideoLibraryResponse(BaseModel):
    items: list[EspVideoLibraryItem]
    total: int
    page_num: int
    page_size: int
    advertiser_id: str
    oauth_account_id: Optional[int] = None


class MaterialBatchMetaRequest(BaseModel):
    photo_ids: list[str] = Field(min_length=1, max_length=200)
    brand_id: Optional[int] = None
    spu_id: Optional[int] = None
    oauth_account_id: Optional[int] = None


class MaterialBatchRefreshRequest(BaseModel):
    photo_ids: list[str] = Field(min_length=1, max_length=100)


class MaterialBatchRefreshResponse(BaseModel):
    items: list[MaterialOut]
    refreshed_count: int
    errors: dict[str, str] = Field(default_factory=dict)


class MaterialBatchDeleteRequest(BaseModel):
    photo_ids: list[str] = Field(min_length=1, max_length=200)
    confirm_with_orders: bool = False


class MaterialDeleteResponse(BaseModel):
    deleted_count: int
    deleted_photo_ids: list[str] = Field(default_factory=list)
    message: str


class MaterialRenameResponse(BaseModel):
    material: MaterialOut
    success: bool
    rename_status: str
    rename_tier_used: Optional[str] = None
    rename_error: Optional[str] = None


class CommentGroupCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    package_type: PackageType
    description: Optional[str] = Field(default=None, max_length=255)
    brand_id: Optional[int] = None
    spu_id: Optional[int] = None


class CommentGroupUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    description: Optional[str] = Field(default=None, max_length=255)
    brand_id: Optional[int] = None
    spu_id: Optional[int] = None


class CommentGroupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    package_type: str
    description: Optional[str] = None
    brand_id: Optional[int] = None
    spu_id: Optional[int] = None
    brand_name: Optional[str] = None
    spu_name: Optional[str] = None
    item_count: int = 0
    active_item_count: int = 0
    created_at: datetime


class CommentItemBatchCreateRequest(BaseModel):
    group_id: int
    package_type: PackageType = "crude"
    content: Optional[str] = None
    contents: Optional[list[str]] = None
    reply_content: Optional[str] = None


class CommentItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    group_id: int
    group_name: Optional[str] = None
    package_type: str
    content: str
    reply_content: Optional[str] = None
    image_path: Optional[str] = None
    is_active: bool
    use_count: int
    created_at: datetime


class CommentItemBatchImportResponse(BaseModel):
    items: list[CommentItemOut]
    imported_count: int
    skipped_duplicate_count: int


class CommentItemUpdateRequest(BaseModel):
    content: Optional[str] = None
    reply_content: Optional[str] = None
    is_active: Optional[bool] = None
    remove_image: bool = False


class CommentItemBatchIdsRequest(BaseModel):
    item_ids: list[int] = Field(min_length=1, max_length=500)


class CommentItemBatchStatusRequest(BaseModel):
    item_ids: list[int] = Field(min_length=1, max_length=500)
    is_active: bool


class GroupAllocationItem(BaseModel):
    group_id: int
    count: int = Field(ge=1, le=200)


class GroupShortageItem(BaseModel):
    group_id: int
    group_name: str
    requested: int
    available: int
    picked: int


class CommentPickPreviewRequest(BaseModel):
    material_id: Optional[int] = None
    photo_id: Optional[str] = None
    group_id: Optional[int] = None
    count: int = Field(default=10, ge=1, le=200)
    group_allocations: Optional[list[GroupAllocationItem]] = None
    exclude_ids: list[int] = Field(default_factory=list)


class CommentPickPreviewResponse(BaseModel):
    material_id: Optional[int] = None
    items: list[CommentItemOut]
    fresh_count: int
    reused_count: int
    exhausted_fresh: bool
    group_shortages: list[GroupShortageItem] = Field(default_factory=list)


class BatchCommentPickPreviewRequest(BaseModel):
    photo_ids: list[str] = Field(min_length=1, max_length=200)
    group_id: Optional[int] = None
    count: int = Field(default=10, ge=1, le=200)
    group_allocations: Optional[list[GroupAllocationItem]] = None
    exclude_ids_by_photo: dict[str, list[int]] = Field(default_factory=dict)


class MaterialCommentPickPreviewItem(CommentPickPreviewResponse):
    photo_id: str


class BatchCommentPickPreviewResponse(BaseModel):
    results: dict[str, MaterialCommentPickPreviewItem]


class FieldMappingRule(BaseModel):
    source: Literal["short_url", "comments", "static_value"]
    separator: Optional[str] = "#"
    value: Optional[str] = ""


class YunyekaGoodsMappingUpsertRequest(BaseModel):
    goods_id: int
    goods_name: Optional[str] = None
    display_name: Optional[str] = Field(default=None, max_length=200)
    packaging_kind: str = Field(default="text_comment", min_length=1, max_length=32)
    requires_comments: Optional[bool] = None
    goods_type: Optional[int] = None
    goods_price: Optional[Decimal] = None
    goods_min_num: Optional[int] = None
    goods_max_num: Optional[int] = None
    goods_beishu: Optional[int] = None
    goods_refund: Optional[int] = None
    goods_cfxd: Optional[int] = None
    raw_params: Optional[list[dict[str, Any]]] = None
    field_mapping: dict[str, FieldMappingRule] = Field(default_factory=dict)
    is_default_crude: bool = False


class YunyekaGoodsMappingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    goods_id: int
    goods_name: str
    display_name: str
    packaging_kind: str
    requires_comments: bool
    goods_type: int
    goods_price: Decimal
    goods_min_num: int
    goods_max_num: int
    goods_beishu: int
    goods_refund: int
    goods_cfxd: int
    raw_params: Any
    field_mapping: dict[str, Any]
    is_default_crude: bool
    updated_at: datetime


class GroupAllocationSnapshot(BaseModel):
    group_id: int
    group_name: Optional[str] = None
    count: int


class PackagingModeOrderItem(BaseModel):
    yunyeka_goods_id: Optional[int] = None
    packaging_kind: Optional[str] = Field(default=None, max_length=32)
    group_id: Optional[int] = None
    group_allocations: Optional[list[GroupAllocationItem]] = None
    comment_count: Optional[int] = Field(default=None, ge=1, le=200)
    selected_comment_ids: Optional[list[int]] = None
    per_material_selected_comment_ids: Optional[dict[str, list[int]]] = None
    order_num: Optional[int] = Field(default=None, ge=1, le=1000000)


class CommentReplyItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: int
    comment_item_id: Optional[int] = None
    comment_content: str
    reply_content: str
    status: str
    matched_kuaishou_comment_id: Optional[str] = None
    matched_reply_to_user_id: Optional[str] = None
    kuaishou_comment_status: Optional[str] = None
    error_message: Optional[str] = None
    replied_at: Optional[datetime] = None
    updated_at: datetime


class CommentReplyTaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_id: int
    material_id: int
    photo_id: str
    advertiser_id: Optional[str] = None
    brand_id: Optional[int] = None
    status: str
    total_count: int
    replied_count: int
    confirmed_hidden_count: int
    suspected_hidden_count: int
    failed_count: int
    poll_attempts: int
    max_poll_attempts: int
    poll_interval_minutes: int
    next_poll_at: Optional[datetime] = None
    last_polled_at: Optional[datetime] = None
    channel_used: Optional[str] = None
    last_error: Optional[str] = None
    completed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    items: list[CommentReplyItemOut] = Field(default_factory=list)


class PackagingOrderCreateRequest(BaseModel):
    material_id: Optional[int] = None
    photo_id: Optional[str] = None
    package_type: Optional[PackageType] = None
    packaging_kind: Optional[str] = Field(default=None, max_length=32)
    group_id: Optional[int] = None
    group_allocations: Optional[list[GroupAllocationItem]] = None
    comment_count: Optional[int] = Field(default=None, ge=1, le=200)
    selected_comment_ids: Optional[list[int]] = None
    yunyeka_goods_id: Optional[int] = None
    order_num: Optional[int] = Field(default=None, ge=1, le=1000000)
    auto_reply_enabled: bool = True


class PackagingOrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    material_id: int
    photo_id: str
    short_url_snapshot: str
    package_type: str
    packaging_kind: str = "text_comment"
    goods_display_name: Optional[str] = None
    group_allocations: Optional[list[dict[str, Any]]] = None
    comment_count: int
    selected_comment_ids: list[int]
    comments_snapshot: list[dict[str, Any]]
    yunyeka_goods_id: Optional[int] = None
    yunyeka_order_id: Optional[str] = None
    customer_sn: str
    order_code: Optional[int] = None
    order_start_num: int
    order_end_num: int
    order_num: int
    order_price: Optional[Decimal] = None
    status: str
    error_message: Optional[str] = None
    confirmed_by: Optional[int] = None
    confirmed_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    created_by: Optional[int] = None
    brand_id: Optional[int] = None
    auto_rule_id: Optional[int] = None
    auto_rule_name: Optional[str] = None
    auto_reply_enabled: bool = True
    reply_task: Optional[CommentReplyTaskOut] = None
    photo_name: Optional[str] = None
    brand_name: Optional[str] = None
    oauth_account_name: Optional[str] = None
    rename_status: Optional[str] = None
    rename_tier_used: Optional[str] = None
    rename_error: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class PackagingOrderComboCreateRequest(BaseModel):
    material_id: Optional[int] = None
    photo_id: Optional[str] = None
    modes: list[PackagingModeOrderItem] = Field(min_length=1, max_length=20)
    auto_reply_enabled: bool = True


class PackagingOrderComboFailure(BaseModel):
    yunyeka_goods_id: Optional[int] = None
    packaging_kind: str
    goods_display_name: Optional[str] = None
    error: str


class PackagingOrderComboCreateResponse(BaseModel):
    created: list[PackagingOrderOut]
    failed: list[PackagingOrderComboFailure]
    total_requested: int
    created_count: int
    failed_count: int


class PackagingOrderBatchCreateRequest(BaseModel):
    photo_ids: list[str] = Field(min_length=1, max_length=200)
    package_type: Optional[PackageType] = None
    group_id: Optional[int] = None
    comment_count: Optional[int] = Field(default=None, ge=1, le=200)
    yunyeka_goods_id: Optional[int] = None
    modes: Optional[list[PackagingModeOrderItem]] = None
    auto_reply_enabled: bool = True


class PackagingOrderBatchFailure(BaseModel):
    photo_id: str
    error: str
    yunyeka_goods_id: Optional[int] = None
    packaging_kind: Optional[str] = None


class PackagingOrderBatchCreateResponse(BaseModel):
    created: list[PackagingOrderOut]
    failed: list[PackagingOrderBatchFailure]
    total_requested: int
    created_count: int
    failed_count: int


class PackagingOrderRetryMatchResponse(BaseModel):
    recovered: bool
    matched_count: int = 0
    total_count: int = 0
    message: str
    order: PackagingOrderOut


class MaterialOrderGroupOut(BaseModel):
    material_id: int
    photo_id: str
    photo_name: Optional[str] = None
    brand_name: Optional[str] = None
    oauth_account_name: Optional[str] = None
    short_url: Optional[str] = None
    cover_url: Optional[str] = None
    video_url: Optional[str] = None
    rename_status: str = "none"
    rename_tier_used: Optional[str] = None
    rename_error: Optional[str] = None
    total_orders: int = 0
    success_count: int = 0
    processing_count: int = 0
    failed_count: int = 0
    packaging_kind_totals: dict[str, int] = Field(default_factory=dict)
    latest_order_at: datetime
    orders: list[PackagingOrderOut] = Field(default_factory=list)


class PendingTagRecoveryItem(BaseModel):
    material_id: int
    photo_id: str
    photo_name: Optional[str] = None
    brand_id: Optional[int] = None
    brand_name: Optional[str] = None
    rename_error: Optional[str] = None
    updated_at: datetime


class PendingTagRecoveryResponse(BaseModel):
    total: int
    dsp_web_active: bool
    items: list[PendingTagRecoveryItem] = Field(default_factory=list)


class ConfirmTagRecoveryRequest(BaseModel):
    material_ids: list[int] = Field(min_length=1, max_length=100)
    dismiss: bool = False


class ConfirmTagRecoveryItemResult(BaseModel):
    material_id: int
    photo_id: str
    success: bool
    error: Optional[str] = None


class ConfirmTagRecoveryResponse(BaseModel):
    total: int
    success_count: int
    failed_count: int
    results: list[ConfirmTagRecoveryItemResult] = Field(default_factory=list)
