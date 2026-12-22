// Shared TypeScript contracts aligned with SPEC.md §4 & §6

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  page?: number;
  page_size?: number;
}

// ---------------- Brands & Products ----------------

export interface BrandBrief {
  id: number;
  code: string;
  name: string;
  logo_text?: string | null;
  accent_color?: string | null;
}

export interface BrandSpuItem {
  id: number;
  brand_id: number;
  name: string;
  code?: string | null;
  description?: string | null;
  sort_order: number;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface BrandSpuBatchImportResponse {
  created: BrandSpuItem[];
  skipped: string[];
}

export interface BrandItem {
  id: number;
  code: string;
  name: string;
  logo_text?: string | null;
  accent_color?: string | null;
  sort_order: number;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface BrandTreeItem extends BrandItem {
  spus: BrandSpuItem[];
}

// ---------------- Auth & RBAC ----------------

export interface UserProfile {
  clip_lab_dev?: boolean;
  id: number;
  username: string;
  display_name: string;
  avatar_path?: string | null;
  avatar_url?: string | null;
  is_active: boolean;
  roles: string[];
  role_ids?: number[];
  permissions: string[];
  brand_ids?: number[];
  brands?: BrandBrief[];
  last_login_at?: string | null;
  must_change_password?: boolean;
  is_deleted?: boolean;
  created_at?: string;
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
  user: UserProfile;
}

export interface PermissionDef {
  id: number;
  code: string;
  name: string;
  module: string;
}

export interface RoleRecord {
  id: number;
  code: string;
  name: string;
  description?: string | null;
  is_system: boolean;
  permissions: string[];
  created_at?: string;
}

export interface UserRecord {
  id: number;
  username: string;
  display_name: string;
  avatar_path?: string | null;
  avatar_url?: string | null;
  is_active: boolean;
  roles: string[];
  role_ids?: number[];
  brand_ids?: number[];
  brands?: BrandBrief[];
  last_login_at?: string | null;
  must_change_password?: boolean;
  is_deleted?: boolean;
  created_at: string;
  updated_at?: string;
}

// ---------------- Audit & System ----------------

export interface AuditLogRecord {
  id: number;
  user_id?: number | null;
  username?: string | null;
  display_name?: string | null;
  operator_role?: string | null;
  action: string;
  action_label?: string;
  action_description?: string;
  resource_type: string;
  resource_label?: string;
  resource_id?: string | null;
  method: string;
  path: string;
  ip_address?: string | null;
  status_code: number;
  request_summary?: Record<string, unknown> | null;
  response_summary?: Record<string, unknown> | null;
  created_at: string;
}

export type CredentialProvider =
  | "kuaishou_open"
  | "kuaishou_dsp_web"
  | "sandbase"
  | "yunyeka";

export interface CredentialStatusItem {
  provider: CredentialProvider;
  label?: string;
  configured: boolean;
  masked_summary?: Record<string, string>;
  masked_fields?: Record<string, string>;
  meta?: Record<string, unknown> | null;
  updated_at?: string | null;
}

export interface SystemConfigItem {
  key: string;
  value: unknown;
  description?: string | null;
  updated_at?: string;
}

export interface LiveMonitorWindowConfig {
  enabled: boolean;
  start: string;
  end: string;
}

// ---------------- Live Monitor & Feishu ----------------

export type LiveInputType = "kuaishou_id" | "profile_url" | "live_url";
export type LiveSourceType = "dsp_authorized" | "public_web";
export type LiveRoomStatus = "live" | "offline" | "unknown";
export type ProbeHealth = "ok" | "error" | "paused_auth";
export type LiveNotifyEvents = "both" | "live_start" | "live_end";
export type LiveProbeMode = "public_auto" | "public_only" | "dsp_authorized" | "data_service_only";

export interface LiveRoom {
  id: number;
  brand_id?: number | null;
  brand_name?: string | null;
  oauth_account_id?: number | null;
  oauth_account_name?: string | null;
  spu_id?: number | null;
  spu_name?: string | null;
  input_raw: string;
  input_type: LiveInputType;
  kuaishou_id?: string | null;
  user_id?: string | null;
  anchor_name: string;
  avatar_url?: string | null;
  live_url: string;
  source_type: LiveSourceType;
  sandbase_fallback_enabled: boolean;
  sandbase_only: boolean;
  feishu_group_id?: number | null;
  feishu_group_ids?: number[];
  feishu_group_name?: string | null;
  notify_events?: LiveNotifyEvents;
  is_monitoring: boolean;
  debounce_threshold?: number | null;
  current_status: LiveRoomStatus;
  probe_health: ProbeHealth;
  pending_status?: string | null;
  pending_count: number;
  live_started_at?: string | null;
  last_checked_at?: string | null;
  last_error?: string | null;
  created_at: string;
  updated_at: string;
}

export interface DspAuthorizedTalent {
  user_id: string;
  user_name: string;
  avatar_url?: string | null;
  living: boolean;
  living_status?: number | null;
  fans_count?: number | null;
  auth_type?: number | null;
  advertiser_id?: string | null;
  oauth_account_id?: number | null;
  oauth_account_name?: string | null;
  brand_id?: number | null;
  brand_name?: string | null;
  spu_id?: number | null;
  spu_name?: string | null;
  already_monitored: boolean;
}

export interface LiveRoomBatchImportDspResponse {
  created: LiveRoom[];
  skipped_user_ids: string[];
}

export interface LiveRoomCheckAllResponse {
  checked: number;
  live_count: number;
  offline_count: number;
  error_count: number;
}

export interface LiveMonitorSettings {
  dashboard_refresh_sec: number;
  monitor_interval_sec: number;
}

export interface FeishuSendLogItem {
  id: number;
  group_id?: number | null;
  group_name?: string | null;
  webhook_id?: number | null;
  webhook_name?: string | null;
  room_id?: number | null;
  anchor_name?: string | null;
  event_type: string;
  success: boolean;
  response_text?: string | null;
  created_at: string;
}

export const LIVE_PROBE_MODE_OPTIONS: Array<{ value: LiveProbeMode; label: string }> = [
  { value: "public_auto", label: "公开直播探测（异常自动切换数据服务）" },
  { value: "public_only", label: "公开直播探测（仅快手网页/探测号）" },
  { value: "dsp_authorized", label: "金牛官方接口（已授权达人）" },
  { value: "data_service_only", label: "仅数据服务探测（按次计费）" },
];

export function getRoomProbeMode(room: LiveRoom): LiveProbeMode {
  if (room.source_type === "dsp_authorized") return "dsp_authorized";
  if (room.sandbase_only) return "data_service_only";
  if (room.sandbase_fallback_enabled) return "public_auto";
  return "public_only";
}

export function getRoomProbeLabel(room: LiveRoom): string {
  if (room.source_type === "dsp_authorized") return "金牛官方接口";
  if (room.sandbase_only) return "仅数据服务探测";
  if (room.sandbase_fallback_enabled) return "公开直播探测（自动备用）";
  return "公开直播探测";
}

export function buildRoomProbePayload(mode: LiveProbeMode): {
  source_type: LiveSourceType;
  sandbase_fallback_enabled: boolean;
  sandbase_only: boolean;
} {
  switch (mode) {
    case "dsp_authorized":
      return { source_type: "dsp_authorized", sandbase_fallback_enabled: false, sandbase_only: false };
    case "data_service_only":
      return { source_type: "public_web", sandbase_fallback_enabled: false, sandbase_only: true };
    case "public_only":
      return { source_type: "public_web", sandbase_fallback_enabled: false, sandbase_only: false };
    case "public_auto":
    default:
      return { source_type: "public_web", sandbase_fallback_enabled: true, sandbase_only: false };
  }
}

export function getLiveLogSourceLabel(sourceUsed: string): string {
  switch (sourceUsed) {
    case "dsp_authorized":
      return "金牛官方接口";
    case "public_web":
      return "公开直播探测";
    case "sandbase_fallback":
      return "数据服务自动切换";
    case "sandbase":
      return "数据服务接口";
    default:
      return sourceUsed || "未知来源";
  }
}

export interface LiveStatusLog {
  id: number;
  room_id: number;
  event_type: "live_start" | "live_end" | "check_error" | "recovered" | string;
  status: string;
  source_used: string;
  duration_seconds?: number | null;
  detail?: Record<string, unknown> | null;
  created_at: string;
}

export interface FeishuWebhook {
  id: number;
  group_id: number;
  name: string;
  webhook_url_masked?: string;
  has_secret?: boolean;
  is_active: boolean;
  last_test_at?: string | null;
  last_test_status?: string | null;
  created_at?: string;
}

export interface FeishuGroup {
  id: number;
  brand_id?: number | null;
  brand_name?: string | null;
  oauth_account_id?: number | null;
  oauth_account_name?: string | null;
  spu_id?: number | null;
  spu_name?: string | null;
  name: string;
  description?: string | null;
  is_active: boolean;
  webhooks: FeishuWebhook[];
  created_at: string;
  updated_at: string;
}

// ---------------- Materials, Comments, Packaging, Yunyeka ----------------

export type RenameStatus = "none" | "pending" | "success" | "failed";
export type VisibilityStatus = "public" | "deleted" | "hidden" | "unknown";
export type PackageType = "crude" | "refined";
export type PackagingOrderStatus =
  | "pending"
  | "processing"
  | "waiting_manual"
  | "completed"
  | "abnormal"
  | "refunding"
  | "refunded"
  | "failed";

export interface MaterialRecord {
  id: number;
  photo_id: string;
  brand_id?: number | null;
  spu_id?: number | null;
  oauth_account_id?: number | null;
  brand_name?: string | null;
  spu_name?: string | null;
  oauth_account_name?: string | null;
  advertiser_id?: string | null;
  photo_name?: string | null;
  photo_tag?: string[] | null;
  cover_url?: string | null;
  video_url?: string | null;
  short_url?: string | null;
  share_text?: string | null;
  short_url_fetched_at?: string | null;
  is_packaged: boolean;
  package_count: number;
  order_total_count?: number;
  order_success_count?: number;
  order_processing_count?: number;
  order_failed_count?: number;
  packaging_kind_totals?: Record<string, number>;
  completed_kind_totals?: Record<string, number>;
  rename_status: RenameStatus;
  rename_tier_used?: string | null;
  rename_error?: string | null;
  renamed_at?: string | null;
  visibility_status: VisibilityStatus;
  visibility_updated_at?: string | null;
  metrics_snapshot?: MaterialMetricsSnapshot | null;
  metrics_updated_at?: string | null;
  creator_account_id?: number | null;
  created_at: string;
  updated_at: string;
}

export interface MaterialBatchLookupResponse {
  items: MaterialRecord[];
  total: number;
  cached_count: number;
  fetched_count: number;
  errors: Record<string, string>;
}

export interface OAuthAccountOption {
  id: number;
  account_name: string;
  brand_id?: number | null;
  brand_name?: string | null;
  oauth_account_id?: number | null;
  oauth_account_name?: string | null;
  spu_id?: number | null;
  spu_name?: string | null;
  primary_advertiser_id?: string | null;
  advertiser_count: number;
  status: string;
}

export interface MaterialPreviewItem {
  photo_id: string;
  found_in_esp: boolean;
  photo_name?: string | null;
  photo_tag: string[];
  duration?: string | null;
  cover_url?: string | null;
  video_url?: string | null;
  create_time?: number | null;
  is_packaged: boolean;
  already_in_ledger: boolean;
  has_short_url: boolean;
  advertiser_id?: string | null;
  oauth_account_id?: number | null;
}

export interface MaterialPreviewLookupResponse {
  items: MaterialPreviewItem[];
  total: number;
}

export interface EspAdvertiserOption {
  advertiser_id: string;
  advertiser_name?: string | null;
  oauth_account_id: number;
  oauth_account_name: string;
  brand_id?: number | null;
}

export interface EspVideoLibraryItem {
  photo_id: string;
  photo_name?: string | null;
  photo_tag: string[];
  cover_url?: string | null;
  duration?: string | null;
  create_time?: number | null;
  photo_status?: number | null;
  advertiser_id: string;
  already_in_ledger: boolean;
}

export interface EspVideoLibraryResponse {
  items: EspVideoLibraryItem[];
  total: number;
  page_num: number;
  page_size: number;
  advertiser_id: string;
  oauth_account_id?: number | null;
}

export interface MaterialBatchRefreshResponse {
  items: MaterialRecord[];
  refreshed_count: number;
  errors: Record<string, string>;
}

export interface MaterialDeleteResponse {
  deleted_count: number;
  deleted_photo_ids: string[];
  message: string;
}

export interface CommentItemBatchImportResponse {
  items: CommentItem[];
  imported_count: number;
  skipped_duplicate_count: number;
}

export interface MaterialRenameResponse {
  material: MaterialRecord;
  success: boolean;
  rename_status: string;
  rename_tier_used?: string | null;
  rename_error?: string | null;
}

export interface CommentGroup {
  id: number;
  brand_id?: number | null;
  spu_id?: number | null;
  brand_name?: string | null;
  spu_name?: string | null;
  name: string;
  package_type: PackageType;
  description?: string | null;
  item_count?: number;
  active_item_count?: number;
  created_at: string;
}

export interface CommentItem {
  id: number;
  group_id: number;
  group_name?: string | null;
  package_type: PackageType;
  content: string;
  reply_content?: string | null;
  image_path?: string | null;
  is_active: boolean;
  use_count: number;
  created_at: string;
}

export interface GroupAllocationItem {
  group_id: number;
  count: number;
}

export interface GroupAllocationSnapshot {
  group_id: number;
  group_name?: string | null;
  count: number;
}

export interface GroupShortageItem {
  group_id: number;
  group_name: string;
  requested: number;
  available: number;
  picked: number;
}

export interface CommentPickPreviewResponse {
  material_id?: number;
  items: CommentItem[];
  fresh_count: number;
  reused_count: number;
  exhausted_fresh: boolean;
  group_shortages?: GroupShortageItem[];
}

export interface MaterialCommentPickPreviewItem extends CommentPickPreviewResponse {
  photo_id: string;
}

export interface BatchCommentPickPreviewResponse {
  results: Record<string, MaterialCommentPickPreviewItem>;
}

export interface CommentSnapshotItem {
  id: number;
  group_id?: number | null;
  group_name?: string | null;
  content: string;
  reply_content?: string | null;
  image_path?: string | null;
}

export interface PackagingOrder {
  id: number;
  brand_id?: number | null;
  material_id: number;
  photo_id: string;
  photo_name?: string | null;
  brand_name?: string | null;
  oauth_account_name?: string | null;
  rename_status?: string | null;
  rename_tier_used?: string | null;
  rename_error?: string | null;
  short_url_snapshot: string;
  package_type: PackageType;
  packaging_kind?: string;
  goods_display_name?: string | null;
  group_allocations?: GroupAllocationSnapshot[] | null;
  comment_count: number;
  selected_comment_ids: number[];
  comments_snapshot: CommentSnapshotItem[];
  yunyeka_goods_id?: number | null;
  yunyeka_order_id?: string | null;
  customer_sn: string;
  order_code?: number | null;
  order_start_num: number;
  order_end_num: number;
  order_num: number;
  order_price?: string | number | null;
  status: PackagingOrderStatus;
  error_message?: string | null;
  confirmed_by?: number | null;
  confirmed_at?: string | null;
  completed_at?: string | null;
  created_by?: number | null;
  auto_rule_id?: number | null;
  auto_rule_name?: string | null;
  auto_reply_enabled?: boolean;
  reply_task?: CommentReplyTask | null;
  created_at: string;
  updated_at: string;
}

export interface PackagingOrderRetryMatchResponse {
  recovered: boolean;
  matched_count: number;
  total_count: number;
  message: string;
  order: PackagingOrder;
}

export type CommentReplyItemStatus =
  | "pending"
  | "replied"
  | "confirmed_hidden"
  | "suspected_hidden"
  | "failed";

export interface CommentReplyItem {
  id: number;
  task_id: number;
  comment_item_id?: number | null;
  comment_content: string;
  reply_content: string;
  status: CommentReplyItemStatus | string;
  matched_kuaishou_comment_id?: string | null;
  matched_reply_to_user_id?: string | null;
  kuaishou_comment_status?: string | null;
  error_message?: string | null;
  replied_at?: string | null;
  updated_at: string;
}

export interface CommentReplyTask {
  id: number;
  order_id: number;
  material_id: number;
  photo_id: string;
  advertiser_id?: string | null;
  brand_id?: number | null;
  status: "pending" | "polling" | "completed" | "partial_hidden" | "failed" | string;
  total_count: number;
  replied_count: number;
  confirmed_hidden_count: number;
  suspected_hidden_count: number;
  failed_count: number;
  poll_attempts: number;
  max_poll_attempts: number;
  poll_interval_minutes: number;
  next_poll_at?: string | null;
  last_polled_at?: string | null;
  channel_used?: string | null;
  last_error?: string | null;
  completed_at?: string | null;
  created_at: string;
  updated_at: string;
  items: CommentReplyItem[];
}

export type MetricDateMode =
  | "today"
  | "yesterday"
  | "recent_3d"
  | "recent_7d"
  | "recent_30d"
  | "follow_rule_date";

export type MetricSortBy =
  | "cost_desc"
  | "gmv_desc"
  | "roi_desc"
  | "create_time_desc";

export interface MetricRangeFilter {
  min?: number | null;
  max?: number | null;
}

export interface MetricFilters {
  cost_total?: MetricRangeFilter;
  gmv?: MetricRangeFilter;
  roi?: MetricRangeFilter;
  order_count?: MetricRangeFilter;
  impressions?: MetricRangeFilter;
  clicks?: MetricRangeFilter;
  ctr?: MetricRangeFilter;
  cvr?: MetricRangeFilter;
  cpm?: MetricRangeFilter;
  play_3s_rate?: MetricRangeFilter;
  play_5s_rate?: MetricRangeFilter;
  play_end_rate?: MetricRangeFilter;
}

export interface MaterialMetricsSnapshot {
  cost_total: number;
  gmv: number;
  roi: number;
  order_count: number;
  impressions: number;
  clicks: number;
  ctr: number;
  cvr: number;
  cpm: number;
  play_3s_rate?: number;
  play_5s_rate?: number;
  play_end_rate?: number;
  metric_date_mode?: string | null;
  start_date?: string | null;
  end_date?: string | null;
  sources?: string[];
}

export interface AutoPackagingRule {
  id: number;
  name: string;
  brand_id?: number | null;
  brand_name?: string | null;
  oauth_account_id?: number | null;
  oauth_account_name?: string | null;
  spu_id?: number | null;
  spu_name?: string | null;
  oauth_account_ids: number[];
  include_keywords: string[];
  exclude_keywords: string[];
  date_mode: "recent_days" | "fixed_range" | string;
  recent_days: number;
  fixed_start_date?: string | null;
  fixed_end_date?: string | null;
  metric_date_mode?: MetricDateMode | string;
  metric_filters?: MetricFilters;
  metric_sort_by?: MetricSortBy | string;
  modes_config: Array<PackagingModeOrderPayload & { goods_display_name?: string }>;
  auto_reply_enabled: boolean;
  enabled: boolean;
  interval_minutes: number;
  max_materials_per_run: number;
  max_materials_per_day: number;
  min_balance_guard: string | number;
  feishu_group_id?: number | null;
  feishu_group_ids?: number[];
  feishu_group_name?: string | null;
  today_ordered_count: number;
  total_ordered_count?: number;
  pending_queue_count?: number;
  paused_queue_count?: number;
  last_run_at?: string | null;
  next_run_at?: string | null;
  last_run_status: string;
  last_error?: string | null;
  created_by?: number | null;
  created_at: string;
  updated_at: string;
}

export interface AutoPackagingRuleUpsertPayload {
  name: string;
  brand_id: number;
  spu_id?: number | null;
  oauth_account_ids: number[];
  include_keywords: string[];
  exclude_keywords: string[];
  date_mode: "recent_days" | "fixed_range";
  recent_days: number;
  fixed_start_date?: string | null;
  fixed_end_date?: string | null;
  metric_date_mode?: MetricDateMode;
  metric_filters?: MetricFilters;
  metric_sort_by?: MetricSortBy;
  modes_config: PackagingModeOrderPayload[];
  auto_reply_enabled: boolean;
  interval_minutes: number;
  max_materials_per_run?: number;
  max_materials_per_day?: number;
  min_balance_guard?: number | string;
  feishu_group_id?: number | null;
  feishu_group_ids?: number[];
}

export interface AutoPackagingRun {
  id: number;
  rule_id: number;
  trigger_type: "scheduled" | "manual" | "dry_run" | string;
  status: string;
  scanned_count: number;
  matched_count: number;
  skipped_packaged_count: number;
  ordered_material_count: number;
  created_order_count: number;
  failed_order_count: number;
  estimated_cost: string | number;
  balance_snapshot?: string | number | null;
  details: Array<Record<string, unknown>>;
  error_message?: string | null;
  started_at: string;
  finished_at?: string | null;
}

export interface AutoPackagingDryRunItem {
  photo_id: string;
  photo_name?: string | null;
  advertiser_id?: string | null;
  oauth_account_id?: number | null;
  create_time?: number | null;
  cover_url?: string | null;
  already_in_ledger: boolean;
  metrics?: MaterialMetricsSnapshot | null;
}

export interface AutoPackagingDryRunResponse {
  rule_id: number;
  scanned_count: number;
  skipped_packaged_count: number;
  matched_count: number;
  estimated_cost_per_material: string | number;
  total_estimated_cost: string | number;
  current_balance?: string | number | null;
  metric_date_mode?: string;
  metric_start_date?: string | null;
  metric_end_date?: string | null;
  items: AutoPackagingDryRunItem[];
  warnings?: string[];
  errors: string[];
}

export interface PackagingModeOrderPayload {
  yunyeka_goods_id?: number;
  packaging_kind?: string;
  group_id?: number;
  group_allocations?: GroupAllocationItem[];
  comment_count?: number;
  selected_comment_ids?: number[];
  per_material_selected_comment_ids?: Record<string, number[]>;
  order_num?: number;
}

export interface PackagingOrderComboFailure {
  yunyeka_goods_id?: number | null;
  packaging_kind: string;
  goods_display_name?: string | null;
  error: string;
}

export interface PackagingOrderComboCreateResponse {
  created: PackagingOrder[];
  failed: PackagingOrderComboFailure[];
  total_requested: number;
  created_count: number;
  failed_count: number;
}

export interface PackagingOrderBatchFailure {
  photo_id: string;
  error: string;
  yunyeka_goods_id?: number | null;
  packaging_kind?: string | null;
}

export interface PackagingOrderBatchCreateResponse {
  created: PackagingOrder[];
  failed: PackagingOrderBatchFailure[];
  total_requested: number;
  created_count: number;
  failed_count: number;
}

export interface MaterialOrderGroup {
  material_id: number;
  photo_id: string;
  photo_name?: string | null;
  brand_name?: string | null;
  oauth_account_name?: string | null;
  short_url?: string | null;
  cover_url?: string | null;
  video_url?: string | null;
  rename_status: string;
  rename_tier_used?: string | null;
  rename_error?: string | null;
  total_orders: number;
  success_count: number;
  processing_count: number;
  failed_count: number;
  packaging_kind_totals: Record<string, number>;
  latest_order_at: string;
  orders: PackagingOrder[];
}

export interface YunyekaAccountInfo {
  id?: number | string;
  userName?: string;
  userBalance?: string | number;
  configured?: boolean;
  error?: string;
}

export interface YunyekaGoodsParam {
  name: string;
  model: string;
  options?: unknown;
  isInput?: unknown;
  rules?: unknown;
  placeholder?: string;
}

export interface YunyekaGoodsItem {
  id: number;
  goodsType: number;
  goodsStatus: number;
  goodsName: string;
  goodsPrice: string | number;
  goodsMinNum: number;
  goodsMaxNum: number;
  goodsRefund: number;
  goodsCfxd: number;
  goodsBeiShu?: number;
  goodsUnit?: string;
  params?: YunyekaGoodsParam[];
  paramsValue?: string;
}

export interface FieldMappingRule {
  source: "short_url" | "comments" | "static_value";
  separator?: string;
  value?: string;
}

export interface YunyekaGoodsMapping {
  id?: number;
  goods_id: number;
  goods_name: string;
  display_name: string;
  packaging_kind: string;
  requires_comments: boolean;
  goods_type: number;
  goods_price: string | number;
  goods_min_num: number;
  goods_max_num: number;
  goods_refund: number;
  goods_cfxd: number;
  goods_beishu?: number;
  raw_params?: YunyekaGoodsParam[];
  field_mapping: Record<string, FieldMappingRule>;
  is_default_crude: boolean;
  updated_at?: string;
}

// ---------------- Creator Visibility ----------------

export interface CreatorAccount {
  id: number;
  brand_id?: number | null;
  brand_name?: string | null;
  spu_id?: number | null;
  spu_name?: string | null;
  oauth_account_id?: number | null;
  oauth_account_name?: string | null;
  advertiser_id?: string | null;
  has_esp_cookie?: boolean;
  label: string;
  kuaishou_uid?: string | null;
  nickname?: string | null;
  avatar_url?: string | null;
  status: "active" | "expired" | "unknown";
  last_checked_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface QrSessionResponse {
  session_id: string;
  qr_base64: string;
  status?: string;
  message?: string;
}

export interface QrSessionPollResponse {
  session_id: string;
  status: "pending" | "scanned" | "success" | "expired" | "failed";
  message?: string;
  account?: CreatorAccount | null;
}

export interface VisibilityEspVideoItem {
  photo_id: string;
  photo_name?: string | null;
  photo_tag: string[];
  cover_url?: string | null;
  video_url?: string | null;
  duration?: string | null;
  create_time?: number | null;
  photo_status?: number | null;
  photo_source?: string | null;
  work_id?: string | null;
  advertiser_id?: string | null;
  already_in_ledger: boolean;
  visibility_status: VisibilityStatus | string;
}

export interface VisibilityEspVideoListResponse {
  items: VisibilityEspVideoItem[];
  total: number;
  page_num: number;
  page_size: number;
  advertiser_id?: string | null;
  oauth_account_id?: number | null;
}

export interface VisibilityDeletePreviewItem {
  photo_id: string;
  work_id?: string | null;
  photo_name?: string | null;
  cover_url?: string | null;
  photo_source?: string | null;
  photo_status?: number | null;
  planned_action: "sync_and_delete" | "delete_only" | "skip_deleted";
  planned_label: string;
  can_execute: boolean;
  note?: string | null;
}

export interface VisibilityDeletePreviewResponse {
  creator_account_id: number;
  creator_account_label: string;
  account_status: string;
  has_esp_sync_capability: boolean;
  total: number;
  executable_count: number;
  sync_and_delete_count: number;
  delete_only_count: number;
  skip_count: number;
  items: VisibilityDeletePreviewItem[];
}

export interface VisibilityBatchDeleteItemResult {
  photo_id: string;
  work_id?: string | null;
  action: string;
  result_status: "success" | "skipped" | "failed";
  visibility_status: string;
  step_detail?: string | null;
  error_message?: string | null;
}

export interface VisibilityBatchDeleteResponse {
  total: number;
  success_count: number;
  skipped_count: number;
  failed_count: number;
  results: VisibilityBatchDeleteItemResult[];
}

export interface VisibilityLogRecord {
  id: number;
  brand_id?: number | null;
  brand_name?: string | null;
  oauth_account_id?: number | null;
  oauth_account_name?: string | null;
  spu_id?: number | null;
  spu_name?: string | null;
  material_id?: number | null;
  photo_id: string;
  creator_account_id?: number | null;
  creator_account_label?: string | null;
  action: "sync_and_delete" | "delete_only" | "hide" | "restore" | string;
  result_status: "success" | "failed";
  error_message?: string | null;
  operator_id?: number | null;
  created_by?: number | null;
  operator_name?: string | null;
  created_at: string;
}

// ---------------- Stage 2: Credential Pools & Multi-Account OAuth ----------------

export interface CredentialPoolItem {
  id: number;
  provider: CredentialProvider;
  label: string;
  public_identifier?: string | null;
  masked_summary: Record<string, string>;
  meta: Record<string, unknown>;
  sort_order: number;
  is_active: boolean;
  status: "active" | "exhausted" | "error" | "disabled" | string;
  last_checked_at?: string | null;
  last_error?: string | null;
  created_at: string;
  updated_at: string;
}

export interface CredentialPoolListResponse {
  provider: string;
  total: number;
  items: CredentialPoolItem[];
  total_balance?: string | null;
}

export interface ClashProxyGroupItem {
  name: string;
  type: string;
  proxies: string[];
  now?: string | null;
}

export interface ClashProxyNodeItem {
  name: string;
  type: string;
}

export interface SandbaseNetworkConfig {
  base_url: string;
  custom_base_url: string;
  base_url_source: "db" | "env" | "default" | string;
  proxy_url_masked?: string | null;
  has_proxy: boolean;
  proxy_source: "db" | "env" | "none" | string;
  effective_mode: "relay_and_proxy" | "relay" | "proxy" | "direct" | string;
  route_label: string;
  clash_controller_url?: string | null;
  has_clash_secret?: boolean;
  agency_yaml_exists?: boolean;
  selected_group?: string | null;
  selected_node?: string | null;
  clash_groups?: ClashProxyGroupItem[];
  clash_nodes?: ClashProxyNodeItem[];
}

export interface SandbaseNetworkTestResult {
  ok: boolean;
  reachable: boolean;
  status_code?: number | null;
  latency_ms: number;
  effective_base_url: string;
  proxy_used: boolean;
  route_label: string;
  message: string;
  exit_ip?: string | null;
  exit_location?: string | null;
  is_mainland_cn?: boolean | null;
}

export interface SandbaseLocalProxyDetectResult {
  found: boolean;
  proxy_url?: string | null;
  controller_url?: string | null;
  source: string;
  message: string;
}

export interface SandbaseAgencyImportResult {
  ok: boolean;
  saved_path: string;
  proxy_url_masked?: string | null;
  controller_url?: string | null;
  controller_reachable: boolean;
  groups: ClashProxyGroupItem[];
  nodes: ClashProxyNodeItem[];
  selected_group?: string | null;
  selected_node?: string | null;
  message: string;
}

export interface SandbaseClashNodesResult {
  controller_url?: string | null;
  controller_reachable: boolean;
  groups: ClashProxyGroupItem[];
  nodes: ClashProxyNodeItem[];
  selected_group?: string | null;
  selected_node?: string | null;
  agency_yaml_exists: boolean;
  message: string;
}

export interface SandbaseClashSelectNodeResult {
  ok: boolean;
  switched_live: boolean;
  group_name: string;
  node_name: string;
  message: string;
}

export interface KuaishouAdvertiserItem {
  advertiser_id: string;
  advertiser_name?: string | null;
  company_name?: string | null;
}

export interface KuaishouOAuthAccountItem {
  id: number;
  account_name: string;
  brand_id?: number | null;
  brand_name?: string | null;
  oauth_account_id?: number | null;
  oauth_account_name?: string | null;
  spu_id?: number | null;
  spu_name?: string | null;
  advertiser_ids: string[];
  advertisers?: KuaishouAdvertiserItem[];
  advertiser_count: number;
  primary_advertiser_id?: string | null;
  status: "valid" | "expiring" | "expired" | "error" | string;
  access_token_expires_at?: string | null;
  refresh_token_expires_at?: string | null;
  next_auto_refresh_at?: string | null;
  last_refreshed_at?: string | null;
  last_synced_at?: string | null;
  last_error?: string | null;
  created_at: string;
  updated_at: string;
}

export interface WebQrSessionStatus {
  session_id: string;
  provider: string;
  label: string;
  status: "initializing" | "pending" | "confirmed" | "expired" | "error" | string;
  qr_image_base64?: string | null;
  saved_item_id?: number | null;
  error?: string | null;
}

export interface InAppNotification {
  id: number;
  category: string;
  level: "info" | "success" | "warning" | "error" | string;
  title: string;
  content: string;
  brand_id?: number | null;
  rule_id?: number | null;
  target_path?: string | null;
  meta?: Record<string, unknown> | null;
  is_read: boolean;
  read_at?: string | null;
  created_at: string;
}

export interface InAppNotificationListResponse {
  items: InAppNotification[];
  total: number;
  unread_count: number;
  page: number;
  page_size: number;
}

export interface PendingTagRecoveryItem {
  material_id: number;
  photo_id: string;
  photo_name?: string | null;
  brand_id?: number | null;
  brand_name?: string | null;
  oauth_account_id?: number | null;
  oauth_account_name?: string | null;
  spu_id?: number | null;
  spu_name?: string | null;
  rename_error?: string | null;
  updated_at: string;
}

export interface PendingTagRecoveryResponse {
  total: number;
  dsp_web_active: boolean;
  items: PendingTagRecoveryItem[];
}

export interface ConfirmTagRecoveryResponse {
  total: number;
  success_count: number;
  failed_count: number;
  results: Array<{
    material_id: number;
    photo_id: string;
    success: boolean;
    error?: string | null;
  }>;
}

export interface PendingDeleteRecoveryItem {
  log_id: number;
  photo_id: string;
  creator_account_id: number;
  creator_account_label: string;
  account_active: boolean;
  action: string;
  error_message?: string | null;
  created_at: string;
}

export interface PendingDeleteRecoveryResponse {
  total: number;
  items: PendingDeleteRecoveryItem[];
}

export interface ConfirmDeleteRecoveryResponse {
  total: number;
  success_count: number;
  failed_count: number;
  results: VisibilityBatchDeleteItemResult[];
}
