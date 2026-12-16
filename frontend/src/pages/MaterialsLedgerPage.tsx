import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { createPortal } from "react-dom";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  Bot,
  CheckCircle2,
  CheckSquare,
  ChevronDown,
  ChevronUp,
  ClipboardList,
  Copy,
  Download,
  Edit3,
  FileSearch,
  Film,
  GripVertical,
  Layers,
  PackagePlus,
  RefreshCw,
  RotateCcw,
  Search,
  Shuffle,
  SlidersHorizontal,
  Sparkles,
  Tag,
  Trash2,
} from "lucide-react";
import { AuthImage } from "@/components/AuthImage";
import { AutoPackagingTab } from "@/components/AutoPackagingTab";
import { DateRangePicker } from "@/components/DateRangePicker";
import { GlassCard } from "@/components/GlassCard";
import { Modal } from "@/components/Modal";
import { OrderDetailDrawer } from "@/components/OrderDetailDrawer";
import { PermissionGate } from "@/components/PermissionGate";
import { CommentReplyStatusPill, ReplyProgressBar } from "@/components/ReplyProgressBar";
import {
  OrderStatusBadge,
  RenameStatusBadge,
  StatusBadge,
  VisibilityStatusBadge,
} from "@/components/StatusBadge";
import { useToast } from "@/components/Toast";
import { TruncatedText } from "@/components/TruncatedText";
import { VideoPlayerModal, VideoPreviewCell } from "@/components/VideoPreviewCell";
import { api, fetchAuthenticatedImageUrl, unwrapList } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import {
  BUILTIN_PACKAGING_KINDS,
  formatBalance,
  formatDateTime,
  formatOrderErrorMessage,
  getPackagingKindLabel,
  ORDER_CODE_LABELS,
} from "@/lib/format";

const PACKAGING_KIND_ORDER: Record<string, number> = {
  like: 0,
  text_comment: 1,
  image_comment: 2,
  favorite: 3,
  share: 4,
  view: 5,
};

function sortPackagingKindEntries(
  entries: [string, number][]
): [string, number][] {
  return [...entries].sort(([a], [b]) => {
    const oa = PACKAGING_KIND_ORDER[a] ?? 99;
    const ob = PACKAGING_KIND_ORDER[b] ?? 99;
    if (oa !== ob) return oa - ob;
    return a.localeCompare(b);
  });
}
import { PERMS } from "@/lib/permissions";
import type {
  BatchCommentPickPreviewResponse,
  BrandTreeItem,
  CommentGroup,
  CommentItem,
  CommentPickPreviewResponse,
  CommentSnapshotItem,
  ConfirmTagRecoveryResponse,
  EspVideoLibraryItem,
  EspVideoLibraryResponse,
  GroupAllocationItem,
  MaterialBatchLookupResponse,
  MaterialBatchRefreshResponse,
  MaterialDeleteResponse,
  MaterialOrderGroup,
  MaterialPreviewItem,
  MaterialPreviewLookupResponse,
  MaterialRecord,
  MaterialRenameResponse,
  OAuthAccountOption,
  PackagingModeOrderPayload,
  PackagingOrder,
  PackagingOrderBatchCreateResponse,
  PendingTagRecoveryResponse,
  PackagingOrderComboCreateResponse,
  PackagingOrderRetryMatchResponse,
  YunyekaAccountInfo,
  YunyekaGoodsMapping,
} from "@/types/api";

type SearchField = "photo_id" | "photo_name";
type OrderSearchField = "photo_id" | "photo_name" | "order_no";
type PageTab = "ledger" | "orders" | "automation";

const RESERVED_IMAGE_MODE_KEY = "__reserved_image_comment__";
const IMAGE_COMMENT_RESERVED_MSG = "图评下单接口预留中，当前下单渠道暂未启用";

type EditableCount = number | "";

interface SingleModeConfig {
  orderNum: EditableCount;
  allocations: Record<number, EditableCount>;
  preview: CommentPickPreviewResponse | null;
}

interface BatchModeConfig {
  orderNum: EditableCount;
  allocations: Record<number, EditableCount>;
  previews: Record<string, CommentPickPreviewResponse>;
  activePreviewPhotoId?: string;
}

type LedgerColumnKey =
  | "video"
  | "photo_id"
  | "photo_name"
  | "brand_account"
  | "short_url"
  | "packaging_status"
  | "rename_status"
  | "visibility_status"
  | "metrics"
  | "created_at"
  | "actions";

interface LedgerColumnDef {
  key: LedgerColumnKey;
  label: string;
  thClass: string;
}

const DEFAULT_LEDGER_COLUMNS: LedgerColumnDef[] = [
  { key: "video", label: "视频", thClass: "py-3.5 px-3 font-semibold w-16" },
  { key: "photo_id", label: "素材ID", thClass: "py-3.5 px-4 font-semibold" },
  { key: "photo_name", label: "素材昵称", thClass: "py-3.5 px-4 font-semibold" },
  { key: "brand_account", label: "品牌 / 商品", thClass: "py-3.5 px-4 font-semibold" },
  { key: "short_url", label: "快手短链", thClass: "py-3.5 px-4 font-semibold" },
  { key: "packaging_status", label: "包装情况", thClass: "py-3.5 px-4 font-semibold" },
  { key: "rename_status", label: "金牛标签状态", thClass: "py-3.5 px-4 font-semibold" },
  { key: "visibility_status", label: "可见性", thClass: "py-3.5 px-4 font-semibold" },
  { key: "metrics", label: "投放指标", thClass: "py-3.5 px-4 font-semibold whitespace-nowrap" },
  { key: "created_at", label: "导入时间", thClass: "py-3.5 px-4 font-semibold" },
  { key: "actions", label: "操作", thClass: "py-3.5 px-4 font-semibold text-right" },
];

const LEDGER_COLUMN_MAP: Record<LedgerColumnKey, LedgerColumnDef> = Object.fromEntries(
  DEFAULT_LEDGER_COLUMNS.map((c) => [c.key, c])
) as Record<LedgerColumnKey, LedgerColumnDef>;

const LEDGER_COLUMNS_STORAGE_KEY = "materials_ledger_columns_v1";

interface StoredLedgerColumnPrefs {
  order: LedgerColumnKey[];
  hidden: LedgerColumnKey[];
}

function loadLedgerColumnPrefs(): StoredLedgerColumnPrefs {
  const defaultOrder = DEFAULT_LEDGER_COLUMNS.map((c) => c.key);
  try {
    const raw = window.localStorage.getItem(LEDGER_COLUMNS_STORAGE_KEY);
    if (!raw) return { order: defaultOrder, hidden: [] };
    const parsed = JSON.parse(raw) as Partial<StoredLedgerColumnPrefs>;
    const validSet = new Set<LedgerColumnKey>(defaultOrder);
    const seen = new Set<LedgerColumnKey>();
    const order: LedgerColumnKey[] = [];
    for (const k of parsed.order || []) {
      if (validSet.has(k) && !seen.has(k)) {
        seen.add(k);
        order.push(k);
      }
    }
    for (const k of defaultOrder) {
      if (!seen.has(k)) {
        const actionsIdx = order.indexOf("actions");
        if (actionsIdx >= 0) {
          order.splice(actionsIdx, 0, k);
        } else {
          order.push(k);
        }
      }
    }
    const hidden = Array.from(
      new Set((parsed.hidden || []).filter((k): k is LedgerColumnKey => validSet.has(k)))
    );
    if (hidden.length >= order.length) {
      return { order, hidden: [] };
    }
    return { order, hidden };
  } catch {
    return { order: defaultOrder, hidden: [] };
  }
}

function parseEditableCountInput(raw: string): EditableCount {
  if (raw.trim() === "") return "";
  const parsed = Number(raw);
  if (!Number.isFinite(parsed)) return "";
  if (parsed < 0) return 0;
  return Math.floor(parsed);
}

function parsePositiveInt(val: EditableCount | undefined): number {
  if (typeof val !== "number" || !Number.isFinite(val) || val <= 0) return 0;
  return Math.floor(val);
}

function validateModeOrderCount(
  goods: YunyekaGoodsMapping | undefined,
  count: EditableCount
): string | null {
  if (!goods) return "请选择嗨创商品";
  if (count === "") return "请输入下单数量";
  if (!Number.isFinite(count) || count < 1) {
    return "数量必须大于 0";
  }
  if (count < goods.goods_min_num) {
    return `当前数量 ${count} 低于该商品最低下单要求（${goods.goods_min_num}）`;
  }
  if (count > goods.goods_max_num) {
    return `当前数量 ${count} 超过该商品最高下单限制（${goods.goods_max_num}）`;
  }
  if (goods.goods_beishu && goods.goods_beishu > 1 && count % goods.goods_beishu !== 0) {
    return `当前数量 ${count} 需为 ${goods.goods_beishu} 的倍数`;
  }
  return null;
}

function stripLeadingNumbering(text: string): string {
  return text.replace(/^\s*\d+[.、)）]\s*/, "").trim();
}

function formatLocalYMD(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function formatCreateTime(ms?: number | null): string | null {
  if (!ms || typeof ms !== "number") return null;
  const d = new Date(ms > 1e12 ? ms : ms * 1000);
  if (Number.isNaN(d.getTime())) return null;
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  return `${d.getFullYear()}-${mm}-${dd} ${hh}:${mi}`;
}

interface PrioritizedGroup {
  group: CommentGroup;
  priority: number;
  suffix: string;
}

export function MaterialsLedgerPage() {
  const { showToast } = useToast();
  const { user, can } = useAuth();
  const isSuperAdmin = Boolean(user?.roles?.includes("super_admin"));
  const [searchParams] = useSearchParams();

  const canLedger = can(PERMS.MATERIAL_READ);
  const canOrders = can(PERMS.ORDER_READ);
  const canAutomation = can(PERMS.AUTOMATION_READ);
  const defaultPermittedTab: PageTab = canLedger
    ? "ledger"
    : canOrders
    ? "orders"
    : "automation";

  const initialTab = searchParams.get("tab");
  const [activeTab, setActiveTab] = useState<PageTab>(() => {
    if (initialTab === "orders" && canOrders) return "orders";
    if (initialTab === "automation" && canAutomation) return "automation";
    if (initialTab === "ledger" && canLedger) return "ledger";
    return defaultPermittedTab;
  });

  useEffect(() => {
    const t = searchParams.get("tab");
    if (t === "ledger" && canLedger) {
      setActiveTab("ledger");
    } else if (t === "orders" && canOrders) {
      setActiveTab("orders");
    } else if (t === "automation" && canAutomation) {
      setActiveTab("automation");
    } else if (
      (activeTab === "ledger" && !canLedger) ||
      (activeTab === "orders" && !canOrders) ||
      (activeTab === "automation" && !canAutomation)
    ) {
      setActiveTab(defaultPermittedTab);
    }
  }, [searchParams, canLedger, canOrders, canAutomation, activeTab, defaultPermittedTab]);
  const [activeOrderCount, setActiveOrderCount] = useState<number>(0);
  const [automationRefreshTick, setAutomationRefreshTick] = useState<number>(0);

  const [materials, setMaterials] = useState<MaterialRecord[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);

  // Brand & Account Cascade Filter
  const [brandTree, setBrandTree] = useState<BrandTreeItem[]>([]);
  const [oauthAccounts, setOauthAccounts] = useState<OAuthAccountOption[]>([]);
  const [filterBrandId, setFilterBrandId] = useState<number | null>(null);
  const [filterAccountId, setFilterAccountId] = useState<number | null>(null);

  // Filters
  const [searchField, setSearchField] = useState<SearchField>("photo_id");
  const [searchQuery, setSearchQuery] = useState("");
  const [filterPackaged, setFilterPackaged] = useState<string>("");
  const [filterRename, setFilterRename] = useState<string>("");
  const [filterVisibility, setFilterVisibility] = useState<string>("");
  const [filterImportStartDate, setFilterImportStartDate] = useState<string>("");
  const [filterImportEndDate, setFilterImportEndDate] = useState<string>("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const [manualRefreshing, setManualRefreshing] = useState(false);

  // Creator-confirmed tag recovery
  const [pendingTagRecovery, setPendingTagRecovery] =
    useState<PendingTagRecoveryResponse | null>(null);
  const [tagRecoveryModalOpen, setTagRecoveryModalOpen] = useState(false);
  const [selectedRecoveryMatIds, setSelectedRecoveryMatIds] = useState<number[]>([]);
  const [tagRecoverySubmitting, setTagRecoverySubmitting] = useState(false);

  // Video Preview Modal & Media Hydration
  const [videoModalMat, setVideoModalMat] = useState<{
    photo_id: string;
    photo_name?: string | null;
    cover_url?: string | null;
    video_url?: string | null;
  } | null>(null);
  const mediaRequestedRef = React.useRef<Set<string>>(new Set());
  const renamePollCountRef = React.useRef<number>(0);

  // Busy states
  const [refreshingUrlId, setRefreshingUrlId] = useState<string | null>(null);
  const [retryingRenameId, setRetryingRenameId] = useState<string | null>(null);

  // Selection & batch actions
  const [selectedPhotoIds, setSelectedPhotoIds] = useState<Set<string>>(new Set());
  const [batchRefreshing, setBatchRefreshing] = useState(false);

  // Batch meta modal
  const [batchMetaOpen, setBatchMetaOpen] = useState(false);
  const [batchMetaBrandId, setBatchMetaBrandId] = useState<string>("");
  const [batchMetaSpuId, setBatchMetaSpuId] = useState<string>("");
  const [batchMetaAccountId, setBatchMetaAccountId] = useState<string>("");
  const [savingBatchMeta, setSavingBatchMeta] = useState(false);

  // Delete confirmation modal (single or batch)
  const [deleteTargets, setDeleteTargets] = useState<MaterialRecord[]>([]);
  const [deleting, setDeleting] = useState(false);

  // ESP Library Import modal
  const [espModalOpen, setEspModalOpen] = useState(false);
  const [espBrandId, setEspBrandId] = useState<string>("");
  const [espSpuId, setEspSpuId] = useState<string>("");
  const [espAccountId, setEspAccountId] = useState<string>("");
  const [espQuery, setEspQuery] = useState("");
  const [espStartDate, setEspStartDate] = useState<string>("");
  const [espEndDate, setEspEndDate] = useState<string>("");
  const [espPage, setEspPage] = useState<number>(1);
  const [espTotal, setEspTotal] = useState<number>(0);
  const [espItems, setEspItems] = useState<EspVideoLibraryItem[]>([]);
  const [espLoading, setEspLoading] = useState(false);
  const [espSelectedIds, setEspSelectedIds] = useState<Set<string>>(new Set());
  const [espImporting, setEspImporting] = useState(false);

  // Batch lookup modal (2-step preview -> import)
  const [lookupOpen, setLookupOpen] = useState(false);
  const [lookupInput, setLookupInput] = useState("");
  const [lookupBrandId, setLookupBrandId] = useState<string>("");
  const [lookupSpuId, setLookupSpuId] = useState<string>("");
  const [lookupAccountId, setLookupAccountId] = useState<string>("");
  const [lookupStep, setLookupStep] = useState<"input" | "preview">("input");
  const [lookupPreviewItems, setLookupPreviewItems] = useState<MaterialPreviewItem[]>([]);
  const [lookupMissingIds, setLookupMissingIds] = useState<string[]>([]);
  const [lookupPreviewSelected, setLookupPreviewSelected] = useState<Set<string>>(new Set());
  const [lookupPreviewLoading, setLookupPreviewLoading] = useState(false);
  const [lookupLoading, setLookupLoading] = useState(false);
  const [lookupProgress, setLookupProgress] = useState<{ done: number; total: number } | null>(null);

  // Order detail drawer
  const [drawerMaterial, setDrawerMaterial] = useState<MaterialRecord | null>(null);

  // Packaging workbench modal (v2 multi-mode combo)
  const [pkgMaterial, setPkgMaterial] = useState<MaterialRecord | null>(null);
  const [groups, setGroups] = useState<CommentGroup[]>([]);
  const [goodsMappings, setGoodsMappings] = useState<YunyekaGoodsMapping[]>([]);
  const [yunyekaInfo, setYunyekaInfo] = useState<YunyekaAccountInfo | null>(null);
  const [refreshingPkgShortUrl, setRefreshingPkgShortUrl] = useState(false);
  const [selectedModeKeys, setSelectedModeKeys] = useState<string[]>([]);
  const [modeConfigs, setModeConfigs] = useState<Record<string, SingleModeConfig>>({});
  const [pickingModeKey, setPickingModeKey] = useState<string | null>(null);
  const [swappingCommentKey, setSwappingCommentKey] = useState<string | null>(null);
  const [singleAutoReplyEnabled, setSingleAutoReplyEnabled] = useState(true);
  const [submittingOrder, setSubmittingOrder] = useState(false);

  // Batch packaging modal (v2 multi-mode batch)
  const [batchPkgOpen, setBatchPkgOpen] = useState(false);
  const [batchPkgMaterials, setBatchPkgMaterials] = useState<MaterialRecord[]>([]);
  const [batchSelectedModeKeys, setBatchSelectedModeKeys] = useState<string[]>([]);
  const [batchModeConfigs, setBatchModeConfigs] = useState<Record<string, BatchModeConfig>>({});
  const [batchPickingModeKey, setBatchPickingModeKey] = useState<string | null>(null);
  const [batchSwappingKey, setBatchSwappingKey] = useState<string | null>(null);
  const [batchRerollingPhotoKey, setBatchRerollingPhotoKey] = useState<string | null>(null);
  const [batchAutoReplyEnabled, setBatchAutoReplyEnabled] = useState(true);
  const [batchSubmitting, setBatchSubmitting] = useState(false);

  // Customizable Ledger Table Columns (order + visibility)
  const [colPrefs, setColPrefs] = useState<StoredLedgerColumnPrefs>(() => loadLedgerColumnPrefs());
  const [colConfigOpen, setColConfigOpen] = useState(false);
  const [colConfigPos, setColConfigPos] = useState<{ top: number; right: number } | null>(null);
  const [draggingColKey, setDraggingColKey] = useState<LedgerColumnKey | null>(null);
  const [dragOverColKey, setDragOverColKey] = useState<LedgerColumnKey | null>(null);
  const colConfigBtnRef = useRef<HTMLButtonElement | null>(null);
  const colConfigPopoverRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    try {
      window.localStorage.setItem(LEDGER_COLUMNS_STORAGE_KEY, JSON.stringify(colPrefs));
    } catch {
      // ignore storage errors
    }
  }, [colPrefs]);

  useEffect(() => {
    if (!colConfigOpen) return;
    const updatePos = () => {
      const btn = colConfigBtnRef.current;
      if (!btn) return;
      const rect = btn.getBoundingClientRect();
      setColConfigPos({
        top: rect.bottom + 8,
        right: Math.max(12, window.innerWidth - rect.right),
      });
    };
    updatePos();

    const onDocClick = (e: MouseEvent) => {
      const target = e.target as Node;
      if (colConfigBtnRef.current?.contains(target)) return;
      if (colConfigPopoverRef.current?.contains(target)) return;
      setColConfigOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setColConfigOpen(false);
    };
    document.addEventListener("mousedown", onDocClick);
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", updatePos);
    window.addEventListener("scroll", updatePos, true);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", updatePos);
      window.removeEventListener("scroll", updatePos, true);
    };
  }, [colConfigOpen]);

  const orderedColumns = useMemo(
    () => colPrefs.order.map((k) => LEDGER_COLUMN_MAP[k]).filter(Boolean),
    [colPrefs.order]
  );

  const visibleColumns = useMemo(
    () => orderedColumns.filter((c) => !colPrefs.hidden.includes(c.key)),
    [orderedColumns, colPrefs.hidden]
  );

  const reorderLedgerColumn = useCallback((fromKey: LedgerColumnKey, toKey: LedgerColumnKey) => {
    if (fromKey === toKey) return;
    setColPrefs((prev) => {
      const next = [...prev.order];
      const fromIdx = next.indexOf(fromKey);
      const toIdx = next.indexOf(toKey);
      if (fromIdx === -1 || toIdx === -1) return prev;
      next.splice(fromIdx, 1);
      next.splice(toIdx, 0, fromKey);
      return { ...prev, order: next };
    });
  }, []);

  const moveLedgerColumnStep = (key: LedgerColumnKey, delta: -1 | 1) => {
    setColPrefs((prev) => {
      const next = [...prev.order];
      const idx = next.indexOf(key);
      const targetIdx = idx + delta;
      if (idx === -1 || targetIdx < 0 || targetIdx >= next.length) return prev;
      const [item] = next.splice(idx, 1);
      next.splice(targetIdx, 0, item);
      return { ...prev, order: next };
    });
  };

  const toggleLedgerColumnVisible = (key: LedgerColumnKey) => {
    setColPrefs((prev) => {
      const isHidden = prev.hidden.includes(key);
      if (isHidden) {
        return { ...prev, hidden: prev.hidden.filter((k) => k !== key) };
      }
      if (prev.order.length - prev.hidden.length <= 1) {
        showToast("至少保留一列显示", "warning");
        return prev;
      }
      return { ...prev, hidden: [...prev.hidden, key] };
    });
  };

  const resetLedgerColumnPrefs = () => {
    setColPrefs({
      order: DEFAULT_LEDGER_COLUMNS.map((c) => c.key),
      hidden: [],
    });
    showToast("已恢复默认列顺序与显示", "info");
  };

  // Order Center tab state
  const [orderGroups, setOrderGroups] = useState<MaterialOrderGroup[]>([]);
  const [ordersTotal, setOrdersTotal] = useState(0);
  const [ordersLoading, setOrdersLoading] = useState(false);
  const [ordersPage, setOrdersPage] = useState(1);
  const [ordersPageSize, setOrdersPageSize] = useState(10);
  const [orderSearchField, setOrderSearchField] = useState<OrderSearchField>("photo_id");
  const [orderSearch, setOrderSearch] = useState("");
  const [orderFilterType, setOrderFilterType] = useState("");
  const [orderFilterStatus, setOrderFilterStatus] = useState("");
  const [orderFilterSource, setOrderFilterSource] = useState<"" | "auto" | "manual">("");
  const [orderMoreFiltersOpen, setOrderMoreFiltersOpen] = useState(false);
  const [orderFilterStartDate, setOrderFilterStartDate] = useState("");
  const [orderFilterEndDate, setOrderFilterEndDate] = useState("");
  const [syncingOrders, setSyncingOrders] = useState(false);
  const [orderBusyId, setOrderBusyId] = useState<number | null>(null);
  const [expandedOrderIds, setExpandedOrderIds] = useState<Set<number>>(new Set());
  const [expandedMaterialGroupIds, setExpandedMaterialGroupIds] = useState<Set<number>>(
    new Set()
  );

  // Image Lightbox Modal
  const [lightboxImage, setLightboxImage] = useState<string | null>(null);
  const [downloadingImage, setDownloadingImage] = useState(false);

  useEffect(() => {
    let active = true;
    Promise.all([
      api.get<BrandTreeItem[] | { items: BrandTreeItem[]; total?: number }>("/api/v1/brands/tree"),
      api.get<OAuthAccountOption[]>("/api/v1/materials/oauth-accounts"),
    ])
      .then(([bRes, aRes]) => {
        if (!active) return;
        const bList = Array.isArray(bRes) ? bRes : unwrapList(bRes).items;
        setBrandTree(bList);
        setOauthAccounts(Array.isArray(aRes) ? aRes : []);
        if (!isSuperAdmin && bList.length === 1) {
          setFilterBrandId(bList[0].id);
        }
      })
      .catch(() => {
        // ignore initial filter load failures
      });
    return () => {
      active = false;
    };
  }, [isSuperAdmin]);

  const loadMaterials = useCallback(async (opts?: { silent?: boolean }) => {
    const silent = Boolean(opts?.silent);
    if (!silent) {
      setLoading(true);
    }
    try {
      const q = searchQuery.trim();
      const res = await api.get<
        MaterialRecord[] | { items: MaterialRecord[]; total: number }
      >("/api/v1/materials", {
        page,
        page_size: pageSize,
        photo_id: searchField === "photo_id" && q ? q : undefined,
        photo_name: searchField === "photo_name" && q ? q : undefined,
        brand_id: filterBrandId ?? undefined,
        oauth_account_id: filterAccountId ?? undefined,
        packaging_status: filterPackaged || undefined,
        rename_status: filterRename || undefined,
        visibility_status: filterVisibility || undefined,
        import_start_date: filterImportStartDate || undefined,
        import_end_date: filterImportEndDate || undefined,
      });
      const { items, total: t } = unwrapList(res);
      setMaterials(items);
      setTotal(t);
      setDrawerMaterial((prev) =>
        prev ? items.find((m) => m.id === prev.id || m.photo_id === prev.photo_id) ?? prev : null
      );
      const missingMediaIds = items
        .filter((m) => (!m.cover_url || !m.video_url) && !mediaRequestedRef.current.has(m.photo_id))
        .map((m) => m.photo_id);
      if (missingMediaIds.length > 0) {
        missingMediaIds.forEach((id) => mediaRequestedRef.current.add(id));
        void api
          .post<MaterialRecord[]>("/api/v1/materials/batch-refresh-media", {
            photo_ids: missingMediaIds,
          })
          .then((hydrated) => {
            if (!Array.isArray(hydrated) || hydrated.length === 0) return;
            const byId = new Map(hydrated.map((h) => [h.photo_id, h]));
            setMaterials((prev) => prev.map((row) => byId.get(row.photo_id) ?? row));
            setVideoModalMat((prev) => {
              if (!prev) return prev;
              const hit = byId.get(prev.photo_id);
              return hit
                ? {
                    ...prev,
                    cover_url: hit.cover_url ?? prev.cover_url,
                    video_url: hit.video_url ?? prev.video_url,
                  }
                : prev;
            });
          })
          .catch(() => {
            // silent best-effort hydration
          });
      }
    } catch (err) {
      if (!silent) {
        showToast(err instanceof Error ? err.message : "加载素材台账失败", "error");
      }
    } finally {
      if (!silent) {
        setLoading(false);
      }
    }
  }, [
    page,
    pageSize,
    searchField,
    searchQuery,
    filterBrandId,
    filterAccountId,
    filterPackaged,
    filterRename,
    filterVisibility,
    filterImportStartDate,
    filterImportEndDate,
    showToast,
  ]);

  useEffect(() => {
    void loadMaterials();
  }, [loadMaterials]);

  const canRecoverTag = can(PERMS.MATERIAL_RECOVER_TAG);
  const loadPendingTagRecovery = useCallback(async () => {
    if (!canRecoverTag) return;
    try {
      const res = await api.get<PendingTagRecoveryResponse>(
        "/api/v1/materials/pending-tag-recovery"
      );
      setPendingTagRecovery(res);
      setSelectedRecoveryMatIds(res.items.map((x) => x.material_id));
    } catch {
      // ignore if endpoint unavailable
    }
  }, [canRecoverTag]);

  useEffect(() => {
    void loadPendingTagRecovery();
  }, [loadPendingTagRecovery]);

  const handleConfirmTagRecovery = async (dismiss: boolean) => {
    if (selectedRecoveryMatIds.length === 0) {
      showToast("请先选择至少一条素材", "warning");
      return;
    }
    setTagRecoverySubmitting(true);
    try {
      const res = await api.post<ConfirmTagRecoveryResponse>(
        "/api/v1/materials/confirm-tag-recovery",
        { material_ids: selectedRecoveryMatIds, dismiss }
      );
      if (dismiss) {
        showToast(`已忽略 ${res.success_count} 条待补打标记录`, "info");
      } else {
        showToast(
          `补打标完成：成功 ${res.success_count} 条，失败 ${res.failed_count} 条`,
          res.failed_count > 0 ? "warning" : "success"
        );
      }
      setTagRecoveryModalOpen(false);
      await Promise.all([loadPendingTagRecovery(), loadMaterials({ silent: true })]);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "补跑打标失败", "error");
    } finally {
      setTagRecoverySubmitting(false);
    }
  };

  useEffect(() => {
    setSelectedPhotoIds(new Set());
  }, [page, searchField, searchQuery, filterBrandId, filterAccountId, filterPackaged, filterRename, filterVisibility, filterImportStartDate, filterImportEndDate]);

  const loadOauthAccounts = useCallback(async (brandId?: number | null) => {
    try {
      const res = await api.get<OAuthAccountOption[]>("/api/v1/materials/oauth-accounts", {
        brand_id: brandId ?? undefined,
      });
      const list = Array.isArray(res) ? res : [];
      if (brandId == null) {
        setOauthAccounts(list);
      }
      return list;
    } catch {
      return [];
    }
  }, []);

  const loadActiveOrderCount = useCallback(async () => {
    try {
      const [procRes, waitRes] = await Promise.all([
        api.get<PackagingOrder[] | { items: PackagingOrder[]; total: number }>(
          "/api/v1/packaging/orders",
          { status: "processing", page: 1, page_size: 1 }
        ),
        api.get<PackagingOrder[] | { items: PackagingOrder[]; total: number }>(
          "/api/v1/packaging/orders",
          { status: "waiting_manual", page: 1, page_size: 1 }
        ),
      ]);
      const pTotal = unwrapList(procRes).total;
      const wTotal = unwrapList(waitRes).total;
      setActiveOrderCount(pTotal + wTotal);
    } catch {
      // ignore if user lacks permission
    }
  }, []);

  useEffect(() => {
    void loadActiveOrderCount();
  }, [loadActiveOrderCount]);

  const handleRequestRefreshMedia = useCallback(async (photoId: string) => {
    if (mediaRequestedRef.current.has(`single:${photoId}`)) return;
    mediaRequestedRef.current.add(`single:${photoId}`);
    try {
      const hydrated = await api.post<MaterialRecord[]>("/api/v1/materials/batch-refresh-media", {
        photo_ids: [photoId],
      });
      if (Array.isArray(hydrated) && hydrated[0]) {
        const hit = hydrated[0];
        setMaterials((prev) => prev.map((row) => (row.photo_id === photoId ? hit : row)));
        setVideoModalMat((prev) =>
          prev && prev.photo_id === photoId
            ? {
                ...prev,
                cover_url: hit.cover_url ?? prev.cover_url,
                video_url: hit.video_url ?? prev.video_url,
              }
            : prev
        );
      }
    } catch {
      // ignore
    }
  }, []);

  const [retryingOrderIds, setRetryingOrderIds] = useState<Set<number>>(() => new Set());

  const handleRetryFailedCommentOrder = async (order: PackagingOrder) => {
    setRetryingOrderIds((prev) => new Set(prev).add(order.id));
    try {
      const res = await api.post<PackagingOrderRetryMatchResponse>(
        `/api/v1/packaging/orders/${order.id}/retry-match`,
        {}
      );
      showToast(res.message, res.recovered ? "success" : "warning");
      void loadOrdersList({ silent: true });
      if (res.recovered) {
        void loadMaterials({ silent: true });
        void loadActiveOrderCount();
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "重试匹配失败", "error");
    } finally {
      setRetryingOrderIds((prev) => {
        const next = new Set(prev);
        next.delete(order.id);
        return next;
      });
    }
  };

  const loadOrdersList = useCallback(async (opts?: { silent?: boolean }) => {
    const silent = Boolean(opts?.silent);
    if (!silent) {
      setOrdersLoading(true);
    }
    try {
      const packageTypeParam = orderFilterType.startsWith("type:")
        ? orderFilterType.slice(5)
        : undefined;
      const packagingKindParam = orderFilterType.startsWith("kind:")
        ? orderFilterType.slice(5)
        : undefined;
      const res = await api.get<MaterialOrderGroup[] | { items: MaterialOrderGroup[]; total: number }>(
        "/api/v1/packaging/orders/grouped",
        {
          page: ordersPage,
          page_size: ordersPageSize,
          brand_id: filterBrandId ?? undefined,
          search: orderSearch.trim() || undefined,
          search_field: orderSearch.trim() ? orderSearchField : undefined,
          package_type: packageTypeParam,
          packaging_kind: packagingKindParam,
          status: orderFilterStatus || undefined,
          order_source: orderFilterSource || undefined,
          order_start_date: orderFilterStartDate || undefined,
          order_end_date: orderFilterEndDate || undefined,
        }
      );
      const { items, total: t } = unwrapList(res);
      setOrderGroups(items);
      setOrdersTotal(t);
      if (!silent) {
        setExpandedMaterialGroupIds(new Set());
      }
    } catch (err) {
      if (!silent) {
        showToast(err instanceof Error ? err.message : "加载包装订单列表失败", "error");
      }
    } finally {
      if (!silent) {
        setOrdersLoading(false);
      }
    }
  }, [
    ordersPage,
    ordersPageSize,
    filterBrandId,
    orderSearch,
    orderSearchField,
    orderFilterType,
    orderFilterStatus,
    orderFilterSource,
    orderFilterStartDate,
    orderFilterEndDate,
    showToast,
  ]);

  useEffect(() => {
    if (activeTab === "orders") {
      void loadOrdersList();
    }
  }, [activeTab, loadOrdersList]);

  useEffect(() => {
    const hasPendingRename =
      materials.some((m) => m.rename_status === "pending") ||
      (activeTab === "orders" && orderGroups.some((g) => g.rename_status === "pending"));
    if (!hasPendingRename) {
      renamePollCountRef.current = 0;
      return;
    }
    if (renamePollCountRef.current >= 10) {
      return;
    }
    const timer = window.setTimeout(() => {
      renamePollCountRef.current += 1;
      void loadMaterials({ silent: true });
      if (activeTab === "orders") {
        void loadOrdersList({ silent: true });
      }
    }, 2500);
    return () => window.clearTimeout(timer);
  }, [materials, orderGroups, activeTab, loadMaterials, loadOrdersList]);

  const loadPackagingDeps = useCallback(async () => {
    try {
      const [gRes, mRes] = await Promise.all([
        api.get<CommentGroup[] | { items: CommentGroup[]; total: number }>(
          "/api/v1/comments/groups"
        ),
        api
          .get<YunyekaGoodsMapping[] | { items: YunyekaGoodsMapping[]; total: number }>(
            "/api/v1/packaging/yunyeka/mappings"
          )
          .catch(() => []),
      ]);
      const gList = unwrapList(gRes).items;
      const mList = unwrapList(mRes).items;
      setGroups(gList);
      setGoodsMappings(mList);
    } catch {
      // ignore if user doesn't have access
    }
    // Fetch Yunyeka balance non-blockingly so modal opening stays instant
    api
      .get<YunyekaAccountInfo>("/api/v1/packaging/yunyeka/info")
      .then((infoRes) => setYunyekaInfo(infoRes))
      .catch(() => setYunyekaInfo(null));
  }, []);

  useEffect(() => {
    if (activeTab === "orders" && goodsMappings.length === 0) {
      void api
        .get<YunyekaGoodsMapping[] | { items: YunyekaGoodsMapping[]; total: number }>(
          "/api/v1/packaging/yunyeka/mappings"
        )
        .then((res) => setGoodsMappings(unwrapList(res).items))
        .catch(() => undefined);
    }
  }, [activeTab, goodsMappings.length]);

  const orderFilterKindOptions = useMemo(() => {
    const builtinKeys = new Set(BUILTIN_PACKAGING_KINDS.map((k) => k.value));
    const extras = new Map<string, string>();
    for (const gm of goodsMappings) {
      if (gm.packaging_kind && !builtinKeys.has(gm.packaging_kind)) {
        extras.set(gm.packaging_kind, getPackagingKindLabel(gm.packaging_kind));
      }
    }
    for (const grp of orderGroups) {
      for (const o of grp.orders) {
        if (o.packaging_kind && !builtinKeys.has(o.packaging_kind)) {
          extras.set(o.packaging_kind, getPackagingKindLabel(o.packaging_kind));
        }
      }
    }
    return Array.from(extras.entries()).map(([value, label]) => ({ value, label }));
  }, [goodsMappings, orderGroups]);

  const hasConfiguredImageComment = useMemo(
    () => goodsMappings.some((gm) => gm.packaging_kind === "image_comment"),
    [goodsMappings]
  );

  const batchCompatibleGroupScope = useMemo(() => {
    const byType = groups.filter((g) => g.package_type === "crude");
    if (batchPkgMaterials.length === 0) {
      return { groups: byType, hint: null as string | null };
    }
    const firstBrandId = batchPkgMaterials[0].brand_id ?? null;
    const allSameBrandId =
      firstBrandId != null && batchPkgMaterials.every((m) => m.brand_id === firstBrandId)
        ? firstBrandId
        : null;
    const firstSpuId = batchPkgMaterials[0].spu_id ?? null;
    const allSameSpuId =
      allSameBrandId != null &&
      firstSpuId != null &&
      batchPkgMaterials.every((m) => m.spu_id === firstSpuId)
        ? firstSpuId
        : null;

    if (allSameBrandId != null && allSameSpuId != null) {
      const filtered = byType.filter(
        (g) =>
          (g.brand_id === allSameBrandId && g.spu_id === allSameSpuId) ||
          (g.brand_id === allSameBrandId && g.spu_id == null) ||
          (g.brand_id == null && g.spu_id == null)
      );
      filtered.sort((a, b) => {
        const rank = (g: CommentGroup) =>
          g.brand_id === allSameBrandId && g.spu_id === allSameSpuId
            ? 0
            : g.brand_id === allSameBrandId && g.spu_id == null
            ? 1
            : 2;
        return rank(a) - rank(b) || a.id - b.id;
      });
      return { groups: filtered, hint: null as string | null };
    }

    if (allSameBrandId != null) {
      const filtered = byType.filter(
        (g) =>
          (g.brand_id === allSameBrandId && g.spu_id == null) ||
          (g.brand_id == null && g.spu_id == null)
      );
      filtered.sort((a, b) => {
        const aRank = a.brand_id === allSameBrandId ? 0 : 1;
        const bRank = b.brand_id === allSameBrandId ? 0 : 1;
        return aRank - bRank || a.id - b.id;
      });
      return {
        groups: filtered,
        hint: "所选素材包含不同商品或暂未绑定商品，已自动隐藏指定商品分组，仅展示品牌通用/全品牌通用分组",
      };
    }

    const globalOnly = byType.filter((g) => g.brand_id == null && g.spu_id == null);
    return {
      groups: globalOnly,
      hint: "所选素材跨多个品牌或未统一品牌，仅展示全品牌通用分组",
    };
  }, [groups, batchPkgMaterials]);

  const batchCompatibleCrudeGroups = batchCompatibleGroupScope.groups;

  const pkgCompatibleCrudeGroups = useMemo<PrioritizedGroup[]>(() => {
    const byType = groups.filter((g) => g.package_type === "crude");
    if (!pkgMaterial) {
      return byType.map((g) => ({ group: g, priority: 3, suffix: "" }));
    }

    const matBrandId = pkgMaterial.brand_id;
    const matSpuId = pkgMaterial.spu_id;

    const scoped = byType.filter((g) => {
      if (g.brand_id == null && g.spu_id == null) return true;
      if (matBrandId != null && g.brand_id === matBrandId && g.spu_id == null) return true;
      if (matBrandId != null && matSpuId != null && g.brand_id === matBrandId && g.spu_id === matSpuId) {
        return true;
      }
      return false;
    });

    const prioritized: PrioritizedGroup[] = scoped.map((g) => {
      if (
        matBrandId != null &&
        g.brand_id === matBrandId &&
        matSpuId != null &&
        g.spu_id === matSpuId
      ) {
        return { group: g, priority: 1, suffix: " · ★ 本商品" };
      }
      if (matBrandId != null && g.brand_id === matBrandId && g.spu_id == null) {
        return { group: g, priority: 2, suffix: " · 品牌通用" };
      }
      return { group: g, priority: 3, suffix: " · 全品牌通用" };
    });

    prioritized.sort((a, b) => a.priority - b.priority || a.group.id - b.group.id);
    return prioritized;
  }, [groups, pkgMaterial]);

  const spusForBrand = useCallback(
    (brandIdStr: string) => {
      if (!brandIdStr) return [];
      const bid = Number(brandIdStr);
      return brandTree.find((b) => b.id === bid)?.spus ?? [];
    },
    [brandTree]
  );

  const accountsForBrand = useCallback(
    (brandIdStr: string) => {
      if (!brandIdStr) return oauthAccounts;
      const bid = Number(brandIdStr);
      return oauthAccounts.filter((a) => a.brand_id === bid || a.brand_id == null);
    },
    [oauthAccounts]
  );

  const filterBrandAccounts = useMemo(
    () =>
      filterBrandId != null
        ? oauthAccounts.filter((a) => a.brand_id === filterBrandId || a.brand_id == null)
        : [],
    [oauthAccounts, filterBrandId]
  );

  const openLookupModal = async () => {
    const allAccs = await loadOauthAccounts(null);
    const defaultBrand =
      !isSuperAdmin && brandTree.length === 1
        ? String(brandTree[0].id)
        : filterBrandId !== null
        ? String(filterBrandId)
        : "";
    const brandAccs = defaultBrand
      ? allAccs.filter((a) => a.brand_id === Number(defaultBrand) || a.brand_id == null)
      : allAccs;
    const preferredAcc =
      filterAccountId !== null
        ? brandAccs.find((a) => a.id === filterAccountId && a.status !== "expired")
        : undefined;
    const firstValidAcc = preferredAcc ?? brandAccs.find((a) => a.status !== "expired");
    const defaultAcc = firstValidAcc ? String(firstValidAcc.id) : "";
    setLookupBrandId(defaultBrand);
    setLookupSpuId("");
    setLookupAccountId(defaultAcc);
    setLookupStep("input");
    setLookupPreviewItems([]);
    setLookupMissingIds([]);
    setLookupPreviewSelected(new Set());
    setLookupOpen(true);
  };

  const lookupAccountOptions = useMemo(
    () => accountsForBrand(lookupBrandId),
    [accountsForBrand, lookupBrandId]
  );

  const effectiveLookupBrandIdStr = useMemo(() => {
    if (lookupBrandId) return lookupBrandId;
    const acc =
      lookupAccountOptions.find((a) => String(a.id) === lookupAccountId) ??
      oauthAccounts.find((a) => String(a.id) === lookupAccountId);
    if (acc?.brand_id != null) return String(acc.brand_id);
    if (brandTree.length === 1) return String(brandTree[0].id);
    return "";
  }, [lookupBrandId, lookupAccountOptions, oauthAccounts, lookupAccountId, brandTree]);

  const lookupSpuOptions = useMemo(
    () => spusForBrand(effectiveLookupBrandIdStr),
    [spusForBrand, effectiveLookupBrandIdStr]
  );

  const espAccountOptions = useMemo(
    () => accountsForBrand(espBrandId),
    [accountsForBrand, espBrandId]
  );

  const espSpuOptions = useMemo(
    () => spusForBrand(espBrandId),
    [spusForBrand, espBrandId]
  );

  const batchMetaAccountOptions = useMemo(
    () => accountsForBrand(batchMetaBrandId),
    [accountsForBrand, batchMetaBrandId]
  );

  const batchMetaSpuOptions = useMemo(
    () => spusForBrand(batchMetaBrandId),
    [spusForBrand, batchMetaBrandId]
  );

  const loadEspLibrary = useCallback(
    async (opts?: {
      accountId?: string;
      brandId?: string;
      pageNum?: number;
      query?: string;
      startDate?: string;
      endDate?: string;
    }) => {
      const targetAcc = opts?.accountId ?? espAccountId;
      const targetBrand = opts?.brandId ?? espBrandId;
      const targetPage = opts?.pageNum ?? espPage;
      const targetQuery = opts?.query ?? espQuery;
      const targetStart = opts?.startDate ?? espStartDate;
      const targetEnd = opts?.endDate ?? espEndDate;
      if (!targetAcc) {
        setEspItems([]);
        setEspTotal(0);
        return;
      }
      setEspLoading(true);
      try {
        const res = await api.get<EspVideoLibraryResponse>("/api/v1/materials/esp-library", {
          oauth_account_id: Number(targetAcc),
          brand_id: targetBrand ? Number(targetBrand) : undefined,
          query_value: targetQuery.trim() || undefined,
          start_date: targetStart || undefined,
          end_date: targetEnd || undefined,
          days: !targetStart && !targetEnd ? 30 : undefined,
          page_num: targetPage,
          page_size: 20,
        });
        setEspItems(res.items || []);
        setEspTotal(res.total || 0);
      } catch (err) {
        showToast(err instanceof Error ? err.message : "查询金牛视频库失败", "error");
        setEspItems([]);
        setEspTotal(0);
      } finally {
        setEspLoading(false);
      }
    },
    [espAccountId, espBrandId, espPage, espQuery, espStartDate, espEndDate, showToast]
  );

  const openEspLibraryModal = async () => {
    const allAccs = await loadOauthAccounts(null);
    const defaultBrand =
      !isSuperAdmin && brandTree.length === 1
        ? String(brandTree[0].id)
        : filterBrandId !== null
        ? String(filterBrandId)
        : brandTree[0]
        ? String(brandTree[0].id)
        : "";
    const scoped = defaultBrand
      ? allAccs.filter((a) => a.brand_id === Number(defaultBrand) || a.brand_id == null)
      : allAccs;
    const preferredAcc =
      filterAccountId !== null
        ? scoped.find((a) => a.id === filterAccountId && a.status !== "expired")
        : undefined;
    const firstValidAcc = preferredAcc ?? scoped.find((a) => a.status !== "expired");
    const firstAcc = firstValidAcc ? String(firstValidAcc.id) : "";
    const now = new Date();
    const defaultEnd = formatLocalYMD(now);
    const startObj = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 29);
    const defaultStart = formatLocalYMD(startObj);

    setEspBrandId(defaultBrand);
    setEspSpuId("");
    setEspAccountId(firstAcc);
    setEspQuery("");
    setEspStartDate(defaultStart);
    setEspEndDate(defaultEnd);
    setEspPage(1);
    setEspSelectedIds(new Set());
    setEspItems([]);
    setEspTotal(0);
    setEspModalOpen(true);

    if (firstAcc) {
      await loadEspLibrary({
        accountId: firstAcc,
        brandId: defaultBrand,
        pageNum: 1,
        query: "",
        startDate: defaultStart,
        endDate: defaultEnd,
      });
    }
  };

  const handleImportFromEsp = async () => {
    const ids = Array.from(espSelectedIds);
    if (!espBrandId || !espAccountId) {
      showToast("请先选择入库品牌与关联账户", "warning");
      return;
    }
    if (ids.length === 0) {
      showToast("请先勾选要导入的视频素材", "warning");
      return;
    }
    setEspImporting(true);
    try {
      let totalCnt = 0;
      let fetchedCnt = 0;
      let cachedCnt = 0;
      const allErrors: Record<string, string> = {};
      const chunkSize = 6;
      for (let i = 0; i < ids.length; i += chunkSize) {
        const chunk = ids.slice(i, i + chunkSize);
        const res = await api.post<MaterialBatchLookupResponse>("/api/v1/materials/batch-lookup", {
          photo_ids: chunk,
          brand_id: Number(espBrandId),
          spu_id: espSpuId ? Number(espSpuId) : undefined,
          oauth_account_id: Number(espAccountId),
        });
        totalCnt += res.total || 0;
        fetchedCnt += res.fetched_count || 0;
        cachedCnt += res.cached_count || 0;
        Object.assign(allErrors, res.errors || {});
      }
      const errCount = Object.keys(allErrors).length;
      if (errCount > 0) {
        const previewErrs = Object.entries(allErrors)
          .slice(0, 2)
          .map(([pid, msg]) => `${pid}: ${msg}`)
          .join("；");
        showToast(
          `已导入 ${totalCnt} 条（新查 ${fetchedCnt} / 缓存 ${cachedCnt}），${errCount} 条短链异常：${previewErrs}`,
          "warning"
        );
      } else {
        showToast(
          `成功导入 ${totalCnt} 条素材（新查短链 ${fetchedCnt} / 缓存 ${cachedCnt}）`,
          "success"
        );
      }
      setEspModalOpen(false);
      setEspSelectedIds(new Set());
      await loadMaterials();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "导入失败", "error");
    } finally {
      setEspImporting(false);
    }
  };

  const toggleSelectPhotoId = (photoId: string) => {
    setSelectedPhotoIds((prev) => {
      const next = new Set(prev);
      if (next.has(photoId)) next.delete(photoId);
      else next.add(photoId);
      return next;
    });
  };

  const allPageSelected =
    materials.length > 0 && materials.every((m) => selectedPhotoIds.has(m.photo_id));

  const toggleSelectAllPage = () => {
    setSelectedPhotoIds((prev) => {
      const next = new Set(prev);
      if (allPageSelected) {
        materials.forEach((m) => next.delete(m.photo_id));
      } else {
        materials.forEach((m) => next.add(m.photo_id));
      }
      return next;
    });
  };

  const selectedMaterials = useMemo(
    () => materials.filter((m) => selectedPhotoIds.has(m.photo_id)),
    [materials, selectedPhotoIds]
  );

  const handleBatchCopyShortUrls = () => {
    const urls = selectedMaterials
      .map((m) => m.short_url)
      .filter((u): u is string => Boolean(u && u.trim()));
    if (urls.length === 0) {
      showToast("所选素材暂无可复制的短链", "warning");
      return;
    }
    void navigator.clipboard.writeText(urls.join("\n"));
    showToast(`已复制 ${urls.length} 条短链到剪贴板`, "success");
  };

  const openBatchMetaModal = () => {
    const first = selectedMaterials[0];
    setBatchMetaBrandId(
      first?.brand_id != null
        ? String(first.brand_id)
        : !isSuperAdmin && brandTree.length === 1
        ? String(brandTree[0].id)
        : ""
    );
    setBatchMetaSpuId(first?.spu_id != null ? String(first.spu_id) : "");
    setBatchMetaAccountId(first?.oauth_account_id != null ? String(first.oauth_account_id) : "");
    setBatchMetaOpen(true);
  };

  const handleSaveBatchMeta = async (e: React.FormEvent) => {
    e.preventDefault();
    if (selectedPhotoIds.size === 0) return;
    setSavingBatchMeta(true);
    try {
      const payload: Record<string, unknown> = {
        photo_ids: Array.from(selectedPhotoIds),
        oauth_account_id: batchMetaAccountId ? Number(batchMetaAccountId) : null,
      };
      if (batchMetaBrandId) {
        payload.brand_id = Number(batchMetaBrandId);
        payload.spu_id = batchMetaSpuId ? Number(batchMetaSpuId) : null;
      }
      await api.patch("/api/v1/materials/batch-meta", payload);
      showToast(`已批量更新 ${selectedPhotoIds.size} 条素材归属`, "success");
      setBatchMetaOpen(false);
      setSelectedPhotoIds(new Set());
      await loadMaterials();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "批量设置归属失败", "error");
    } finally {
      setSavingBatchMeta(false);
    }
  };

  const handleBatchRefreshShortUrls = async () => {
    if (selectedPhotoIds.size === 0) return;
    setBatchRefreshing(true);
    try {
      const res = await api.post<MaterialBatchRefreshResponse>(
        "/api/v1/materials/batch-refresh-short-url",
        { photo_ids: Array.from(selectedPhotoIds) }
      );
      const errCount = Object.keys(res.errors || {}).length;
      if (errCount > 0) {
        showToast(
          `已刷新 ${res.refreshed_count} 条短链，${errCount} 条失败`,
          "warning"
        );
      } else {
        showToast(`已刷新 ${res.refreshed_count} 条短链`, "success");
      }
      setSelectedPhotoIds(new Set());
      await loadMaterials();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "批量刷新短链失败", "error");
    } finally {
      setBatchRefreshing(false);
    }
  };

  const handleConfirmDelete = async () => {
    if (deleteTargets.length === 0) return;
    setDeleting(true);
    const hasOrders = deleteTargets.some((m) => m.package_count > 0);
    try {
      if (deleteTargets.length === 1) {
        const target = deleteTargets[0];
        await api.delete<MaterialDeleteResponse>(
          `/api/v1/materials/${encodeURIComponent(target.photo_id)}?confirm_with_orders=${hasOrders ? "true" : "false"}`
        );
        showToast("已删除素材记录", "success");
      } else {
        const res = await api.post<MaterialDeleteResponse>("/api/v1/materials/batch-delete", {
          photo_ids: deleteTargets.map((m) => m.photo_id),
          confirm_with_orders: hasOrders,
        });
        showToast(res.message || `已删除 ${res.deleted_count} 条素材`, "success");
      }
      setDeleteTargets([]);
      setSelectedPhotoIds((prev) => {
        const next = new Set(prev);
        deleteTargets.forEach((m) => next.delete(m.photo_id));
        return next;
      });
      await loadMaterials();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "删除素材失败", "error");
    } finally {
      setDeleting(false);
    }
  };

  const handlePreviewLookup = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!lookupAccountId) {
      showToast("请选择关联账户", "warning");
      return;
    }
    const selectedAccount =
      lookupAccountOptions.find((a) => String(a.id) === lookupAccountId) ??
      oauthAccounts.find((a) => String(a.id) === lookupAccountId);
    const effectiveBrandId = lookupBrandId
      ? Number(lookupBrandId)
      : selectedAccount?.brand_id ??
        (brandTree.length === 1 ? brandTree[0].id : undefined);
    if (!effectiveBrandId) {
      showToast("该通用账户未绑定固定品牌，请先在左侧选择入库所属品牌", "warning");
      return;
    }
    const ids = Array.from(
      new Set(
        lookupInput
          .split(/[\s,;\n\r]+/)
          .map((s) => s.trim())
          .filter(Boolean)
      )
    );
    if (ids.length === 0) {
      showToast("请至少输入一个素材ID", "warning");
      return;
    }
    setLookupPreviewLoading(true);
    try {
      const res = await api.post<MaterialPreviewLookupResponse>(
        "/api/v1/materials/preview-lookup",
        {
          photo_ids: ids,
          brand_id: effectiveBrandId,
          oauth_account_id: Number(lookupAccountId),
        }
      );
      const list = res.items || [];
      const foundItems = list.filter((it) => it.found_in_esp);
      const missingIds = list.filter((it) => !it.found_in_esp).map((it) => it.photo_id);
      setLookupMissingIds(missingIds);

      if (foundItems.length === 0) {
        setLookupPreviewItems([]);
        setLookupPreviewSelected(new Set());
        showToast(
          `未在当前账户视频库查到输入的 ${missingIds.length} 条素材，请核对素材 ID 或切换关联账户`,
          "warning"
        );
        return;
      }

      setLookupPreviewItems(foundItems);
      setLookupPreviewSelected(new Set(foundItems.map((it) => it.photo_id)));
      setLookupStep("preview");
      if (missingIds.length > 0) {
        showToast(
          `已查到 ${foundItems.length} 条素材，另有 ${missingIds.length} 条未在当前账户视频库查到`,
          "warning"
        );
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "查询素材信息失败", "error");
    } finally {
      setLookupPreviewLoading(false);
    }
  };

  const handleConfirmPreviewImport = async () => {
    const ids = Array.from(lookupPreviewSelected);
    if (ids.length === 0) {
      showToast("请至少勾选一条要入库的素材", "warning");
      return;
    }
    const selectedAccount =
      lookupAccountOptions.find((a) => String(a.id) === lookupAccountId) ??
      oauthAccounts.find((a) => String(a.id) === lookupAccountId);
    const effectiveBrandId = lookupBrandId
      ? Number(lookupBrandId)
      : selectedAccount?.brand_id ??
        (brandTree.length === 1 ? brandTree[0].id : undefined);
    if (!effectiveBrandId) {
      showToast("该通用账户未绑定固定品牌，请先在左侧选择入库所属品牌", "warning");
      return;
    }
    setLookupLoading(true);
    if (!lookupSpuId) {
      showToast("请选择关联商品", "warning");
      return;
    }
    setLookupProgress({ done: 0, total: ids.length });
    try {
      let totalCnt = 0;
      let fetchedCnt = 0;
      let cachedCnt = 0;
      const allErrors: Record<string, string> = {};
      const chunkSize = 6;
      for (let i = 0; i < ids.length; i += chunkSize) {
        const chunk = ids.slice(i, i + chunkSize);
        const res = await api.post<MaterialBatchLookupResponse>("/api/v1/materials/batch-lookup", {
          photo_ids: chunk,
          brand_id: effectiveBrandId,
          spu_id: lookupSpuId ? Number(lookupSpuId) : undefined,
          oauth_account_id: Number(lookupAccountId),
        });
        totalCnt += res.total || 0;
        fetchedCnt += res.fetched_count || 0;
        cachedCnt += res.cached_count || 0;
        Object.assign(allErrors, res.errors || {});
        setLookupProgress({ done: Math.min(ids.length, i + chunk.length), total: ids.length });
      }
      const errEntries = Object.entries(allErrors);
      if (errEntries.length > 0) {
        const previewErrs = errEntries
          .slice(0, 2)
          .map(([pid, msg]) => `${pid}: ${msg}`)
          .join("；");
        showToast(
          `同步完成（新增 ${fetchedCnt} / 缓存 ${cachedCnt}），${errEntries.length} 条异常：${previewErrs}`,
          "warning"
        );
      } else {
        showToast(
          `已入库 ${totalCnt} 条素材（新查短链 ${fetchedCnt} / 缓存命中 ${cachedCnt}）`,
          "success"
        );
      }
      setLookupOpen(false);
      setLookupInput("");
      setLookupStep("input");
      setLookupPreviewItems([]);
      setLookupPreviewSelected(new Set());
      await loadMaterials();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "入库失败", "error");
    } finally {
      setLookupLoading(false);
      setLookupProgress(null);
    }
  };

  const handleRefreshShortUrl = async (e: React.MouseEvent, photoId: string) => {
    e.stopPropagation();
    setRefreshingUrlId(photoId);
    try {
      await api.post(`/api/v1/materials/${encodeURIComponent(photoId)}/refresh-short-url`);
      showToast("短链已刷新", "success");
      await loadMaterials();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "刷新短链失败", "error");
    } finally {
      setRefreshingUrlId(null);
    }
  };

  const handleRetryRename = async (e: React.MouseEvent, photoId: string) => {
    e.stopPropagation();
    setRetryingRenameId(photoId);
    try {
      const res = await api.post<MaterialRenameResponse>(
        `/api/v1/materials/${encodeURIComponent(photoId)}/rename`
      );
      if (res.success) {
        showToast("已完成金牛素材打标(已包装)", "success");
      } else {
        showToast(res.rename_error || "金牛打标失败", "error");
      }
      await loadMaterials();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "打标失败", "error");
    } finally {
      setRetryingRenameId(null);
    }
  };

  const openWorkbench = (e: React.MouseEvent, mat: MaterialRecord) => {
    e.stopPropagation();
    setSelectedModeKeys([]);
    setModeConfigs({});
    setPickingModeKey(null);
    setSwappingCommentKey(null);
    setPkgMaterial(mat);
    void loadPackagingDeps();
  };

  const getInitialModeConfig = (gm: YunyekaGoodsMapping): SingleModeConfig => ({
    orderNum: Math.max(1, gm.goods_min_num || 1),
    allocations: {},
    preview: null,
  });

  const toggleSingleMode = (modeKey: string, gm?: YunyekaGoodsMapping) => {
    setSelectedModeKeys((prev) => {
      if (prev.includes(modeKey)) {
        return prev.filter((k) => k !== modeKey);
      }
      return [...prev, modeKey];
    });
    if (gm) {
      setModeConfigs((prev) => {
        if (prev[modeKey]) return prev;
        return { ...prev, [modeKey]: getInitialModeConfig(gm) };
      });
    }
  };

  const updateSingleModeOrderNum = (modeKey: string, nextVal: EditableCount) => {
    const normalized: EditableCount =
      nextVal === "" ? "" : Math.max(0, Math.floor(Number.isFinite(nextVal) ? nextVal : 0));
    setModeConfigs((prev) => {
      const cur = prev[modeKey] || { orderNum: normalized, allocations: {}, preview: null };
      return { ...prev, [modeKey]: { ...cur, orderNum: normalized } };
    });
  };

  const toggleSingleModeGroup = (
    modeKey: string,
    gm: YunyekaGoodsMapping,
    groupId: number
  ) => {
    setModeConfigs((prev) => {
      const cur = prev[modeKey] || getInitialModeConfig(gm);
      const nextAlloc = { ...cur.allocations };
      if (groupId in nextAlloc) {
        delete nextAlloc[groupId];
      } else {
        const isFirst = Object.keys(nextAlloc).length === 0;
        const defaultCount = isFirst
          ? Math.min(200, Math.max(1, gm.goods_min_num || 1))
          : Math.min(200, Math.max(1, gm.goods_beishu || 1));
        nextAlloc[groupId] = defaultCount;
      }
      return {
        ...prev,
        [modeKey]: { ...cur, allocations: nextAlloc, preview: null },
      };
    });
  };

  const updateSingleModeGroupCount = (
    modeKey: string,
    gm: YunyekaGoodsMapping,
    groupId: number,
    nextVal: EditableCount
  ) => {
    const normalized: EditableCount =
      nextVal === ""
        ? ""
        : Math.max(0, Math.min(200, Math.floor(Number.isFinite(nextVal) ? nextVal : 0)));
    setModeConfigs((prev) => {
      const cur = prev[modeKey] || getInitialModeConfig(gm);
      return {
        ...prev,
        [modeKey]: {
          ...cur,
          allocations: { ...cur.allocations, [groupId]: normalized },
          preview: null,
        },
      };
    });
  };

  const handleRefreshPkgShortUrl = async () => {
    if (!pkgMaterial) return;
    setRefreshingPkgShortUrl(true);
    try {
      const updated = await api.post<MaterialRecord>(
        `/api/v1/materials/${encodeURIComponent(pkgMaterial.photo_id)}/refresh-short-url`
      );
      if (updated && updated.short_url) {
        setPkgMaterial(updated);
      }
      showToast("短链已获取", "success");
      await loadMaterials();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "获取短链失败", "error");
    } finally {
      setRefreshingPkgShortUrl(false);
    }
  };

  const runModePickPreview = async (
    modeKey: string,
    gm: YunyekaGoodsMapping,
    reshuffle: boolean
  ) => {
    if (!pkgMaterial) return;
    const cfg = modeConfigs[modeKey] || getInitialModeConfig(gm);
    const allocEntries = Object.entries(cfg.allocations);
    if (allocEntries.length === 0) {
      showToast("请至少选择一个评论分组", "warning");
      return;
    }
    if (allocEntries.some(([, cnt]) => parsePositiveInt(cnt) < 1)) {
      showToast("请为已勾选的评论分组填写大于 0 的数量", "warning");
      return;
    }
    const groupAllocations: GroupAllocationItem[] = allocEntries
      .map(([gid, cnt]) => ({ group_id: Number(gid), count: parsePositiveInt(cnt) }))
      .filter((a) => a.count > 0);
    const requestedTotal = groupAllocations.reduce((sum, a) => sum + a.count, 0);
    if (requestedTotal < 1 || requestedTotal > 200) {
      showToast("抽评总条数需在 1~200 条之间", "warning");
      return;
    }
    setPickingModeKey(modeKey);
    try {
      const excludeIds =
        reshuffle && cfg.preview ? cfg.preview.items.map((i: CommentItem) => i.id) : [];
      const res = await api.post<CommentPickPreviewResponse>("/api/v1/comments/pick-preview", {
        material_id: pkgMaterial.id,
        photo_id: pkgMaterial.photo_id,
        group_allocations: groupAllocations,
        exclude_ids: excludeIds,
      });
      setModeConfigs((prev) => ({
        ...prev,
        [modeKey]: {
          ...(prev[modeKey] || getInitialModeConfig(gm)),
          preview: res,
        },
      }));
    } catch (err) {
      showToast(err instanceof Error ? err.message : "智能抽评失败", "error");
    } finally {
      setPickingModeKey(null);
    }
  };

  const handleSwapModePreviewItem = async (
    modeKey: string,
    gm: YunyekaGoodsMapping,
    targetItem: CommentItem
  ) => {
    if (!pkgMaterial || !targetItem.group_id) return;
    const cfg = modeConfigs[modeKey];
    if (!cfg?.preview) return;
    const targetGroupId = targetItem.group_id;
    const sameGroupIds = cfg.preview.items
      .filter((i) => i.group_id === targetGroupId)
      .map((i) => i.id);
    const swapKey = `${modeKey}:${targetItem.id}`;
    setSwappingCommentKey(swapKey);
    try {
      const res = await api.post<CommentPickPreviewResponse>("/api/v1/comments/pick-preview", {
        material_id: pkgMaterial.id,
        photo_id: pkgMaterial.photo_id,
        group_id: targetGroupId,
        count: 1,
        group_allocations: [{ group_id: targetGroupId, count: 1 }],
        exclude_ids: sameGroupIds,
      });
      const replacement = res.items?.[0];
      if (
        !replacement ||
        replacement.group_id !== targetGroupId ||
        sameGroupIds.includes(replacement.id)
      ) {
        showToast(
          `分组「${targetItem.group_name || "当前分组"}」暂无更多可替换评论`,
          "warning"
        );
        return;
      }
      setModeConfigs((prev) => {
        const cur = prev[modeKey] || getInitialModeConfig(gm);
        if (!cur.preview) return prev;
        return {
          ...prev,
          [modeKey]: {
            ...cur,
            preview: {
              ...cur.preview,
              items: cur.preview.items.map((it) =>
                it.id === targetItem.id ? replacement : it
              ),
            },
          },
        };
      });
    } catch (err) {
      showToast(err instanceof Error ? err.message : "替换评论失败", "error");
    } finally {
      setSwappingCommentKey(null);
    }
  };

  const handleRemoveModePreviewItem = (modeKey: string, targetId: number) => {
    setModeConfigs((prev) => {
      const cur = prev[modeKey];
      if (!cur?.preview) return prev;
      return {
        ...prev,
        [modeKey]: {
          ...cur,
          preview: {
            ...cur.preview,
            items: cur.preview.items.filter((it) => it.id !== targetId),
          },
        },
      };
    });
  };

  const copyCommentContents = (items: Array<{ content: string }>) => {
    const lines = items.map((c) => stripLeadingNumbering(c.content)).filter(Boolean);
    if (lines.length === 0) {
      showToast("暂无可复制的评论文案", "warning");
      return;
    }
    void navigator.clipboard.writeText(lines.join("\n"));
    showToast(`已复制 ${lines.length} 条评论文案`, "success");
  };

  const handleDownloadImage = async (filename: string) => {
    setDownloadingImage(true);
    try {
      const objectUrl = await fetchAuthenticatedImageUrl(filename);
      const a = document.createElement("a");
      a.href = objectUrl;
      a.download = filename.split("/").pop() || "comment-image.png";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(objectUrl);
      showToast("配图已开始下载", "success");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "下载配图失败", "error");
    } finally {
      setDownloadingImage(false);
    }
  };

  const handleSubmitOrder = async () => {
    if (!pkgMaterial) return;
    if (selectedModeKeys.length === 0) {
      showToast("请至少勾选一种包装方式", "warning");
      return;
    }
    const selectedMappings = selectedModeKeys
      .map((key) =>
        key === RESERVED_IMAGE_MODE_KEY
          ? null
          : goodsMappings.find((gm) => `goods:${gm.goods_id}` === key) || null
      );
    const hasReservedImage =
      selectedModeKeys.includes(RESERVED_IMAGE_MODE_KEY) ||
      selectedMappings.some((gm) => gm?.packaging_kind === "image_comment");
    if (hasReservedImage) {
      showToast(IMAGE_COMMENT_RESERVED_MSG, "warning");
      return;
    }
    if (!pkgMaterial.short_url) {
      showToast("请先获取素材短链后再提交下单", "warning");
      return;
    }

    const modesPayload: PackagingModeOrderPayload[] = [];
    for (const key of selectedModeKeys) {
      const gm = goodsMappings.find((m) => `goods:${m.goods_id}` === key);
      if (!gm) continue;
      const cfg = modeConfigs[key] || getInitialModeConfig(gm);
      if (gm.requires_comments) {
        const allocEntries = Object.entries(cfg.allocations);
        if (allocEntries.length === 0) {
          showToast(`「${gm.display_name}」请至少选择一个评论分组`, "warning");
          return;
        }
        if (allocEntries.some(([, cnt]) => parsePositiveInt(cnt) < 1)) {
          showToast(`「${gm.display_name}」请为已勾选的评论分组填写大于 0 的数量`, "warning");
          return;
        }
        const groupAllocations: GroupAllocationItem[] = allocEntries
          .map(([gid, cnt]) => ({ group_id: Number(gid), count: parsePositiveInt(cnt) }))
          .filter((a) => a.count > 0);
        if (groupAllocations.length === 0) {
          showToast(`「${gm.display_name}」请至少选择一个评论分组`, "warning");
          return;
        }
        if (!cfg.preview || cfg.preview.items.length === 0) {
          showToast(`「${gm.display_name}」请先点击「智能抽评预览」确认本次评论内容`, "warning");
          return;
        }
        const errMsg = validateModeOrderCount(gm, cfg.preview.items.length);
        if (errMsg) {
          showToast(`「${gm.display_name}」${errMsg}`, "warning");
          return;
        }
        modesPayload.push({
          yunyeka_goods_id: gm.goods_id,
          packaging_kind: gm.packaging_kind,
          group_allocations: groupAllocations,
          comment_count: cfg.preview.items.length,
          selected_comment_ids: cfg.preview.items.map((i) => i.id),
        });
      } else {
        const errMsg = validateModeOrderCount(gm, cfg.orderNum);
        if (errMsg) {
          showToast(`「${gm.display_name}」${errMsg}`, "warning");
          return;
        }
        modesPayload.push({
          yunyeka_goods_id: gm.goods_id,
          packaging_kind: gm.packaging_kind,
          order_num: parsePositiveInt(cfg.orderNum),
        });
      }
    }

    if (modesPayload.length === 0) {
      showToast("请至少选择一个有效的包装商品", "warning");
      return;
    }

    setSubmittingOrder(true);
    try {
      const res = await api.post<PackagingOrderComboCreateResponse>(
        "/api/v1/packaging/orders/combo",
        {
          material_id: pkgMaterial.id,
          photo_id: pkgMaterial.photo_id,
          modes: modesPayload,
          auto_reply_enabled: singleAutoReplyEnabled,
        }
      );
      if (res.failed_count > 0) {
        const errPreview = res.failed
          .map(
            (f) =>
              `${f.goods_display_name || getPackagingKindLabel(f.packaging_kind)}: ${f.error}`
          )
          .join("；");
        showToast(
          `组合下单完成：成功 ${res.created_count} 笔，失败 ${res.failed_count} 笔（${errPreview}）`,
          res.created_count > 0 ? "warning" : "error"
        );
      } else {
        showToast(
          `已提交 ${res.created_count} 笔独立包装订单至嗨创，后台将自动轮询并在完成后打标「已包装」`,
          "success"
        );
      }
      if (res.created_count > 0) {
        renamePollCountRef.current = 0;
        setPkgMaterial(null);
      }
      await Promise.all([loadMaterials(), loadActiveOrderCount()]);
      if (activeTab === "orders") {
        await loadOrdersList();
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "提交包装订单失败", "error");
    } finally {
      setSubmittingOrder(false);
    }
  };

  const openBatchPkgModal = () => {
    if (selectedMaterials.length === 0) return;
    setBatchPkgMaterials(selectedMaterials);
    setBatchSelectedModeKeys([]);
    setBatchModeConfigs({});
    setBatchPkgOpen(true);
    void loadPackagingDeps();
  };

  const getInitialBatchModeConfig = (gm: YunyekaGoodsMapping): BatchModeConfig => ({
    orderNum: Math.max(1, gm.goods_min_num || 1),
    allocations: {},
    previews: {},
  });

  const toggleBatchMode = (modeKey: string, gm?: YunyekaGoodsMapping) => {
    setBatchSelectedModeKeys((prev) => {
      if (prev.includes(modeKey)) {
        return prev.filter((k) => k !== modeKey);
      }
      return [...prev, modeKey];
    });
    if (gm) {
      setBatchModeConfigs((prev) => {
        if (prev[modeKey]) return prev;
        return { ...prev, [modeKey]: getInitialBatchModeConfig(gm) };
      });
    }
  };

  const updateBatchModeOrderNum = (modeKey: string, nextVal: EditableCount) => {
    const normalized: EditableCount =
      nextVal === "" ? "" : Math.max(0, Math.floor(Number.isFinite(nextVal) ? nextVal : 0));
    setBatchModeConfigs((prev) => {
      const cur = prev[modeKey] || { orderNum: normalized, allocations: {}, previews: {} };
      return { ...prev, [modeKey]: { ...cur, orderNum: normalized } };
    });
  };

  const toggleBatchModeGroup = (
    modeKey: string,
    gm: YunyekaGoodsMapping,
    groupId: number
  ) => {
    setBatchModeConfigs((prev) => {
      const cur = prev[modeKey] || getInitialBatchModeConfig(gm);
      const nextAlloc = { ...cur.allocations };
      if (groupId in nextAlloc) {
        delete nextAlloc[groupId];
      } else {
        const isFirst = Object.keys(nextAlloc).length === 0;
        const defaultCount = isFirst
          ? Math.min(200, Math.max(1, gm.goods_min_num || 1))
          : Math.min(200, Math.max(1, gm.goods_beishu || 1));
        nextAlloc[groupId] = defaultCount;
      }
      return {
        ...prev,
        [modeKey]: {
          ...cur,
          allocations: nextAlloc,
          previews: {},
          activePreviewPhotoId: undefined,
        },
      };
    });
  };

  const updateBatchModeGroupCount = (
    modeKey: string,
    gm: YunyekaGoodsMapping,
    groupId: number,
    nextVal: EditableCount
  ) => {
    const normalized: EditableCount =
      nextVal === ""
        ? ""
        : Math.max(0, Math.min(200, Math.floor(Number.isFinite(nextVal) ? nextVal : 0)));
    setBatchModeConfigs((prev) => {
      const cur = prev[modeKey] || getInitialBatchModeConfig(gm);
      return {
        ...prev,
        [modeKey]: {
          ...cur,
          allocations: { ...cur.allocations, [groupId]: normalized },
          previews: {},
          activePreviewPhotoId: undefined,
        },
      };
    });
  };

  const runBatchModePickPreview = async (
    modeKey: string,
    gm: YunyekaGoodsMapping,
    reroll: boolean
  ) => {
    if (batchPkgMaterials.length === 0) return;
    const cfg = batchModeConfigs[modeKey] || getInitialBatchModeConfig(gm);
    const allocEntries = Object.entries(cfg.allocations);
    if (allocEntries.length === 0) {
      showToast("请先勾选至少一个评论分组并设置抽取数量", "warning");
      return;
    }
    if (allocEntries.some(([, cnt]) => parsePositiveInt(cnt) < 1)) {
      showToast("请为已勾选的评论分组填写大于 0 的数量", "warning");
      return;
    }
    const allocList: GroupAllocationItem[] = allocEntries
      .map(([gid, cnt]) => ({ group_id: Number(gid), count: parsePositiveInt(cnt) }))
      .filter((a) => a.count > 0);
    if (allocList.length === 0) {
      showToast("请先勾选至少一个评论分组并设置抽取数量", "warning");
      return;
    }
    const requestedTotal = allocList.reduce((s, a) => s + a.count, 0);
    if (requestedTotal > 200) {
      showToast("单次智能抽评总条数不能超过 200 条", "warning");
      return;
    }

    const excludeByPhoto: Record<string, number[]> = {};
    if (reroll) {
      for (const m of batchPkgMaterials) {
        const ids = cfg.previews?.[m.photo_id]?.items.map((i) => i.id) || [];
        if (ids.length > 0) excludeByPhoto[m.photo_id] = ids;
      }
    }

    setBatchPickingModeKey(modeKey);
    try {
      const res = await api.post<BatchCommentPickPreviewResponse>(
        "/api/v1/comments/batch-pick-preview",
        {
          photo_ids: batchPkgMaterials.map((m) => m.photo_id),
          group_allocations: allocList,
          exclude_ids_by_photo: excludeByPhoto,
        }
      );
      setBatchModeConfigs((prev) => {
        const cur = prev[modeKey] || getInitialBatchModeConfig(gm);
        const firstPid =
          cur.activePreviewPhotoId && res.results[cur.activePreviewPhotoId]
            ? cur.activePreviewPhotoId
            : batchPkgMaterials[0]?.photo_id;
        return {
          ...prev,
          [modeKey]: {
            ...cur,
            previews: res.results || {},
            activePreviewPhotoId: firstPid,
          },
        };
      });
    } catch (err) {
      showToast(err instanceof Error ? err.message : "批量智能抽评失败", "error");
    } finally {
      setBatchPickingModeKey(null);
    }
  };

  const rerollSingleBatchMaterialPreview = async (
    modeKey: string,
    gm: YunyekaGoodsMapping,
    mat: MaterialRecord
  ) => {
    const cfg = batchModeConfigs[modeKey] || getInitialBatchModeConfig(gm);
    const allocEntries = Object.entries(cfg.allocations);
    if (allocEntries.some(([, cnt]) => parsePositiveInt(cnt) < 1)) {
      showToast("请为已勾选的评论分组填写大于 0 的数量", "warning");
      return;
    }
    const allocList: GroupAllocationItem[] = allocEntries
      .map(([gid, cnt]) => ({ group_id: Number(gid), count: parsePositiveInt(cnt) }))
      .filter((a) => a.count > 0);
    if (allocList.length === 0) return;

    const excludeIds = cfg.previews?.[mat.photo_id]?.items.map((i) => i.id) || [];
    const opKey = `${modeKey}:${mat.photo_id}`;
    setBatchRerollingPhotoKey(opKey);
    try {
      const res = await api.post<CommentPickPreviewResponse>("/api/v1/comments/pick-preview", {
        material_id: mat.id,
        photo_id: mat.photo_id,
        group_allocations: allocList,
        exclude_ids: excludeIds,
      });
      setBatchModeConfigs((prev) => {
        const cur = prev[modeKey] || getInitialBatchModeConfig(gm);
        return {
          ...prev,
          [modeKey]: {
            ...cur,
            previews: {
              ...cur.previews,
              [mat.photo_id]: res,
            },
            activePreviewPhotoId: mat.photo_id,
          },
        };
      });
    } catch (err) {
      showToast(err instanceof Error ? err.message : "刷新该素材抽评失败", "error");
    } finally {
      setBatchRerollingPhotoKey(null);
    }
  };

  const handleSwapBatchPreviewItem = async (
    modeKey: string,
    gm: YunyekaGoodsMapping,
    mat: MaterialRecord,
    targetItem: CommentItem
  ) => {
    if (!targetItem.group_id) return;
    const cfg = batchModeConfigs[modeKey];
    const matPreview = cfg?.previews?.[mat.photo_id];
    if (!matPreview) return;
    const targetGroupId = targetItem.group_id;
    const sameGroupIds = matPreview.items
      .filter((i) => i.group_id === targetGroupId)
      .map((i) => i.id);
    const swapKey = `${modeKey}:${mat.photo_id}:${targetItem.id}`;
    setBatchSwappingKey(swapKey);
    try {
      const res = await api.post<CommentPickPreviewResponse>("/api/v1/comments/pick-preview", {
        material_id: mat.id,
        photo_id: mat.photo_id,
        group_id: targetGroupId,
        count: 1,
        group_allocations: [{ group_id: targetGroupId, count: 1 }],
        exclude_ids: sameGroupIds,
      });
      const replacement = res.items?.[0];
      if (
        !replacement ||
        replacement.group_id !== targetGroupId ||
        sameGroupIds.includes(replacement.id)
      ) {
        showToast(
          `分组「${targetItem.group_name || "当前分组"}」暂无更多可替换评论`,
          "warning"
        );
        return;
      }
      setBatchModeConfigs((prev) => {
        const cur = prev[modeKey] || getInitialBatchModeConfig(gm);
        const curMatPreview = cur.previews?.[mat.photo_id];
        if (!curMatPreview) return prev;
        return {
          ...prev,
          [modeKey]: {
            ...cur,
            previews: {
              ...cur.previews,
              [mat.photo_id]: {
                ...curMatPreview,
                items: curMatPreview.items.map((it) =>
                  it.id === targetItem.id ? replacement : it
                ),
              },
            },
          },
        };
      });
    } catch (err) {
      showToast(err instanceof Error ? err.message : "替换评论失败", "error");
    } finally {
      setBatchSwappingKey(null);
    }
  };

  const handleRemoveBatchPreviewItem = (
    modeKey: string,
    photoId: string,
    targetId: number
  ) => {
    setBatchModeConfigs((prev) => {
      const cur = prev[modeKey];
      const curMatPreview = cur?.previews?.[photoId];
      if (!cur || !curMatPreview) return prev;
      return {
        ...prev,
        [modeKey]: {
          ...cur,
          previews: {
            ...cur.previews,
            [photoId]: {
              ...curMatPreview,
              items: curMatPreview.items.filter((it) => it.id !== targetId),
            },
          },
        },
      };
    });
  };

  const computeBatchModePickStats = useCallback(
    (gm: YunyekaGoodsMapping, cfg: BatchModeConfig) => {
      const rawEntries = Object.entries(cfg.allocations);
      const hasEmptyAlloc = rawEntries.some(([, cnt]) => parsePositiveInt(cnt) < 1);
      const allocations = rawEntries
        .map(([gid, cnt]) => {
          const group = groups.find((g) => g.id === Number(gid));
          const available = group ? group.active_item_count ?? group.item_count ?? 0 : 0;
          const requested = parsePositiveInt(cnt);
          return {
            group_id: Number(gid),
            group_name: group?.name || `分组 #${gid}`,
            requested,
            available,
            pickable: Math.min(requested, available),
          };
        })
        .filter((a) => a.requested > 0);
      const requestedTotal = allocations.reduce((s, a) => s + a.requested, 0);
      const pickableTotal = allocations.reduce((s, a) => s + a.pickable, 0);
      const shortages = allocations.filter((a) => a.requested > a.available);
      let error: string | null = null;
      if (rawEntries.length === 0) {
        error = "请至少勾选一个评论分组并设置数量";
      } else if (hasEmptyAlloc) {
        error = "请为已勾选的评论分组填写大于 0 的数量";
      } else if (pickableTotal <= 0) {
        error = "所选评论分组当前可用启用评论为 0 条";
      } else {
        error = validateModeOrderCount(gm, pickableTotal);
      }
      return { allocations, requestedTotal, pickableTotal, shortages, error };
    },
    [groups]
  );

  const handleSubmitBatchOrder = async () => {
    if (batchSelectedModeKeys.length === 0) {
      showToast("请至少勾选一种包装方式", "warning");
      return;
    }
    const batchMappings = batchSelectedModeKeys.map((key) =>
      key === RESERVED_IMAGE_MODE_KEY
        ? null
        : goodsMappings.find((gm) => `goods:${gm.goods_id}` === key) || null
    );
    const hasReservedImage =
      batchSelectedModeKeys.includes(RESERVED_IMAGE_MODE_KEY) ||
      batchMappings.some((gm) => gm?.packaging_kind === "image_comment");
    if (hasReservedImage) {
      showToast(IMAGE_COMMENT_RESERVED_MSG, "warning");
      return;
    }
    if (batchPkgMaterials.length === 0) {
      showToast("请至少保留一条素材", "warning");
      return;
    }
    if (batchPkgMaterials.some((m) => !m.short_url)) {
      showToast("存在无短链素材，请先点击「剔除无短链素材」或补齐短链", "warning");
      return;
    }

    const modesPayload: PackagingModeOrderPayload[] = [];
    for (const key of batchSelectedModeKeys) {
      const gm = goodsMappings.find((m) => `goods:${m.goods_id}` === key);
      if (!gm) continue;
      const cfg = batchModeConfigs[key] || getInitialBatchModeConfig(gm);
      if (gm.requires_comments) {
        const stats = computeBatchModePickStats(gm, cfg);
        if (stats.error) {
          showToast(`「${gm.display_name}」${stats.error}`, "warning");
          return;
        }
        const perMaterialSelected: Record<string, number[]> = {};
        let hasAnyPreview = false;
        for (const m of batchPkgMaterials) {
          const matPreview = cfg.previews?.[m.photo_id];
          if (matPreview) {
            hasAnyPreview = true;
            const previewErr = validateModeOrderCount(gm, matPreview.items.length);
            if (previewErr) {
              showToast(
                `「${gm.display_name}」素材 ${m.photo_id} 抽评条数不符合要求：${previewErr}`,
                "warning"
              );
              return;
            }
            perMaterialSelected[m.photo_id] = matPreview.items.map((i) => i.id);
          }
        }
        modesPayload.push({
          yunyeka_goods_id: gm.goods_id,
          packaging_kind: gm.packaging_kind,
          group_allocations: stats.allocations.map((a) => ({
            group_id: a.group_id,
            count: a.requested,
          })),
          ...(hasAnyPreview ? { per_material_selected_comment_ids: perMaterialSelected } : {}),
        });
      } else {
        const errMsg = validateModeOrderCount(gm, cfg.orderNum);
        if (errMsg) {
          showToast(`「${gm.display_name}」${errMsg}`, "warning");
          return;
        }
        modesPayload.push({
          yunyeka_goods_id: gm.goods_id,
          packaging_kind: gm.packaging_kind,
          order_num: parsePositiveInt(cfg.orderNum),
        });
      }
    }

    if (modesPayload.length === 0) {
      showToast("请至少选择一个有效的包装商品", "warning");
      return;
    }

    setBatchSubmitting(true);
    try {
      const res = await api.post<PackagingOrderBatchCreateResponse>(
        "/api/v1/packaging/orders/batch",
        {
          photo_ids: batchPkgMaterials.map((m) => m.photo_id),
          modes: modesPayload,
          auto_reply_enabled: batchAutoReplyEnabled,
        }
      );
      if (res.failed_count > 0) {
        const firstErr = res.failed[0]
          ? `${res.failed[0].photo_id}: ${res.failed[0].error}`
          : "";
        showToast(
          `批量下单完成：成功 ${res.created_count} 单，失败 ${res.failed_count} 单${
            firstErr ? `（${firstErr}）` : ""
          }`,
          res.created_count > 0 ? "warning" : "error"
        );
      } else {
        showToast(`批量下单成功，共创建 ${res.created_count} 条包装订单`, "success");
      }
      if (res.created_count > 0) {
        renamePollCountRef.current = 0;
        setBatchPkgOpen(false);
        setSelectedPhotoIds(new Set());
      }
      void Promise.all([
        loadMaterials(),
        loadActiveOrderCount(),
        ...(activeTab === "orders" ? [loadOrdersList()] : []),
      ]).catch(() => undefined);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "批量包装下单失败", "error");
    } finally {
      setBatchSubmitting(false);
    }
  };

  const handleSyncAllOrders = async () => {
    setSyncingOrders(true);
    try {
      const currentActiveIds = orderGroups
        .flatMap((g) => g.orders)
        .filter((o) => o.status === "pending" || o.status === "processing")
        .map((o) => o.id);
      const res = await api.post<{ polled?: number; background_queued?: boolean }>(
        "/api/v1/packaging/orders/sync",
        { order_ids: currentActiveIds }
      );
      showToast(
        res?.background_queued
          ? "已快速刷新当前页最新进度，其余在途订单正在后台同步"
          : "已刷新包装订单最新进度",
        "success"
      );
      await Promise.all([loadOrdersList(), loadActiveOrderCount(), loadMaterials()]);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "同步进度失败", "error");
    } finally {
      setSyncingOrders(false);
    }
  };

  const handleConfirmRefinedOrder = async (orderId: number) => {
    setOrderBusyId(orderId);
    try {
      await api.post(`/api/v1/packaging/orders/${orderId}/confirm-refined`);
      showToast("已确认图评完成并触发金牛打标「已包装」", "success");
      await Promise.all([loadOrdersList(), loadActiveOrderCount(), loadMaterials()]);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "确认图评失败", "error");
    } finally {
      setOrderBusyId(null);
    }
  };

  const handleRetryOrderRename = async (photoId: string) => {
    setRetryingRenameId(photoId);
    try {
      const res = await api.post<MaterialRenameResponse>(
        `/api/v1/materials/${encodeURIComponent(photoId)}/rename`
      );
      if (res.success) {
        showToast("已完成金牛素材打标(已包装)", "success");
      } else {
        showToast(res.rename_error || "金牛打标失败", "error");
      }
      await Promise.all([loadOrdersList(), loadMaterials()]);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "重试打标失败", "error");
    } finally {
      setRetryingRenameId(null);
    }
  };

  const toggleOrderSnapshot = (orderId: number) => {
    setExpandedOrderIds((prev) => {
      const next = new Set(prev);
      if (next.has(orderId)) next.delete(orderId);
      else next.add(orderId);
      return next;
    });
  };

  const copyShortUrl = (e: React.MouseEvent, url?: string | null) => {
    e.stopPropagation();
    if (!url) return;
    void navigator.clipboard.writeText(url);
    showToast("短链已复制", "info");
  };

  const totalPages = Math.max(1, Math.ceil(total / pageSize));

  return (
    <div className="space-y-5">
      {/* Header */}
      <div
        data-tour="materials-header"
        className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4"
      >
        <div>
          <h1 className="text-2xl font-extrabold text-[var(--text-main)]">
            素材短链与包装台账
          </h1>
        </div>
        <div className="flex items-center gap-2.5 flex-wrap">
          <button
            type="button"
            disabled={manualRefreshing}
            onClick={() => {
              setManualRefreshing(true);
              const jobs: Array<Promise<unknown>> = [loadMaterials(), loadActiveOrderCount()];
              if (activeTab === "orders") {
                jobs.push(loadOrdersList());
              } else if (activeTab === "automation") {
                setAutomationRefreshTick((n) => n + 1);
                jobs.push(loadPackagingDeps());
              }
              void Promise.all(jobs).finally(() => {
                setManualRefreshing(false);
                showToast("已刷新最新数据", "success");
              });
            }}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer disabled:opacity-60 active:scale-95 transition-all"
          >
            <RefreshCw
              className={`w-4 h-4 ${
                manualRefreshing || loading || ordersLoading ? "animate-spin" : ""
              }`}
            />
            {manualRefreshing ? "刷新中..." : "刷新"}
          </button>
          <PermissionGate perm={PERMS.MATERIAL_CREATE}>
            <button
              type="button"
              onClick={() => void openEspLibraryModal()}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-sm font-medium cursor-pointer"
            >
              <Film className="w-4 h-4 text-[var(--accent-1)]" />
              从金牛视频库挑选导入
            </button>
            <button
              type="button"
              onClick={() => void openLookupModal()}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-sm font-semibold cursor-pointer"
            >
              <FileSearch className="w-4 h-4" />
              批量查短链 / 录入素材
            </button>
          </PermissionGate>
        </div>
      </div>

      {/* Top Tabs */}
      <div
        data-tour="materials-tabs"
        className="inline-flex items-center gap-1.5 p-1 rounded-2xl glass-panel border border-[var(--border-subtle)]"
      >
        <PermissionGate perm={PERMS.MATERIAL_READ}>
          <button
            type="button"
            onClick={() => setActiveTab("ledger")}
            className={`inline-flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-semibold transition-all cursor-pointer ${
              activeTab === "ledger"
                ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] shadow-sm"
                : "text-[var(--text-muted)] hover:text-[var(--text-main)]"
            }`}
          >
            <Layers className="w-4 h-4" />
            素材台账
          </button>
        </PermissionGate>
        <PermissionGate perm={PERMS.ORDER_READ}>
          <button
            type="button"
            onClick={() => setActiveTab("orders")}
            className={`inline-flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-semibold transition-all cursor-pointer ${
              activeTab === "orders"
                ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] shadow-sm"
                : "text-[var(--text-muted)] hover:text-[var(--text-main)]"
            }`}
          >
            <ClipboardList className="w-4 h-4" />
            包装订单中心
            {activeOrderCount > 0 && (
              <span
                title={`当前进行中订单（执行中 + 待确认）：${activeOrderCount} 笔`}
                className={`px-2 py-0.5 rounded-full text-[11px] font-bold ${
                  activeTab === "orders"
                    ? "bg-white/20 text-white"
                    : "bg-[var(--badge-amber-bg)] text-[var(--tone-amber-text)] border border-[var(--badge-amber-border)]"
                }`}
              >
                {activeOrderCount}
              </span>
            )}
          </button>
        </PermissionGate>
        <PermissionGate perm={PERMS.AUTOMATION_READ}>
          <button
            type="button"
            onClick={() => {
              setActiveTab("automation");
              void loadPackagingDeps();
            }}
            className={`inline-flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-semibold transition-all cursor-pointer ${
              activeTab === "automation"
                ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] shadow-sm"
                : "text-[var(--text-muted)] hover:text-[var(--text-main)]"
            }`}
          >
            <Bot className="w-4 h-4" />
            自动化规则
          </button>
        </PermissionGate>
      </div>

      {activeTab === "ledger" ? (
        <>
          <PermissionGate perm={PERMS.MATERIAL_RECOVER_TAG}>
            {pendingTagRecovery && pendingTagRecovery.total > 0 && (
              <div className="glass-panel rounded-2xl px-4 py-3 border border-amber-500/35 bg-amber-500/10 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
                <div className="flex items-center gap-2 text-[var(--text-main)]">
                  <AlertTriangle className="w-4 h-4 text-[var(--tone-amber-text)] shrink-0" />
                  <span>
                    你有 <strong className="text-[var(--tone-amber-text)]">{pendingTagRecovery.total}</strong> 条素材因登录过期导致打标失败
                    {pendingTagRecovery.dsp_web_active ? "（金牛账号已恢复）" : "（金牛账号待续登）"}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => setTagRecoveryModalOpen(true)}
                  className="px-3 py-1.5 rounded-xl theme-btn-primary text-xs font-semibold shrink-0 cursor-pointer"
                >
                  查看并确认补跑
                </button>
              </div>
            )}
          </PermissionGate>

          {/* Brand & Account Cascade Filter Bar */}
      {brandTree.length > 0 && (
        <div className="glass-panel rounded-2xl px-4 py-3 space-y-2.5 border border-[var(--border-subtle)]">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="text-xs font-semibold text-[var(--text-muted)] shrink-0 mr-1">
              品牌：
            </span>
            {(isSuperAdmin || brandTree.length > 1) && (
              <button
                type="button"
                onClick={() => {
                  setFilterBrandId(null);
                  setFilterAccountId(null);
                  setPage(1);
                }}
                className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-medium border transition-all cursor-pointer ${
                  filterBrandId === null
                    ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] border-transparent shadow-sm"
                    : "bg-[var(--surface)] text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]"
                }`}
              >
                全部
              </button>
            )}
            {brandTree.map((brand) => {
              const active = filterBrandId === brand.id;
              const monogram = (brand.logo_text || brand.name.slice(0, 1) || "品").slice(0, 2);
              const badgeColor = brand.accent_color || "var(--accent-1)";
              return (
                <button
                  key={brand.id}
                  type="button"
                  onClick={() => {
                    setFilterBrandId(brand.id);
                    setFilterAccountId(null);
                    setPage(1);
                  }}
                  className={`inline-flex items-center gap-1.5 pl-1.5 pr-3 py-1 rounded-full text-xs font-medium border transition-all cursor-pointer ${
                    active
                      ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] border-transparent shadow-sm"
                      : "bg-[var(--surface)] text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]"
                  }`}
                >
                  <span
                    className="w-4 h-4 rounded-full flex items-center justify-center text-[10px] font-bold text-white shrink-0"
                    style={{ backgroundColor: badgeColor }}
                  >
                    {monogram}
                  </span>
                  <span>{brand.name}</span>
                </button>
              );
            })}
          </div>

          {filterBrandId !== null && (
            <div className="pt-2 border-t border-[var(--border-subtle)] flex items-center gap-2 flex-wrap">
              <span className="text-xs font-semibold text-[var(--text-muted)] shrink-0 mr-1">
                账户：
              </span>
              <button
                type="button"
                onClick={() => {
                  setFilterAccountId(null);
                  setPage(1);
                }}
                className={`inline-flex items-center px-3 py-1 rounded-full text-xs font-medium border transition-all cursor-pointer ${
                  filterAccountId === null
                    ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] border-transparent shadow-sm"
                    : "bg-[var(--surface)] text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]"
                }`}
              >
                全部
              </button>
              {filterBrandAccounts.length === 0 ? (
                <span className="text-xs text-[var(--text-muted)] px-1">
                  暂无已授权快手账户
                </span>
              ) : (
                filterBrandAccounts.map((acc) => {
                  const active = filterAccountId === acc.id;
                  return (
                    <button
                      key={acc.id}
                      type="button"
                      onClick={() => {
                        setFilterAccountId(acc.id);
                        setPage(1);
                      }}
                      className={`inline-flex items-center px-3 py-1 rounded-full text-xs font-medium border transition-all cursor-pointer ${
                        active
                          ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] border-transparent shadow-sm"
                          : "bg-[var(--surface)] text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]"
                      }`}
                    >
                      {acc.account_name}
                    </button>
                  );
                })
              )}
            </div>
          )}
        </div>
      )}

      {/* Search & Status Filters */}
      <GlassCard data-tour="materials-filters" className="p-4">
        <div className="flex flex-wrap lg:flex-nowrap items-center gap-2.5">
          <div className="w-full lg:w-auto lg:flex-[2] min-w-[220px] flex items-stretch rounded-xl border border-[var(--border-subtle)] bg-[var(--input-bg)] overflow-hidden focus-within:border-[var(--accent-1)] transition-colors">
            <select
              value={searchField}
              onChange={(e) => {
                setSearchField(e.target.value as SearchField);
                setPage(1);
              }}
              aria-label="搜索条件"
              className="px-3 py-2 bg-[var(--select-bg)] border-r border-[var(--border-subtle)] text-xs font-medium text-[var(--text-main)] focus:outline-none shrink-0 cursor-pointer"
            >
              <option value="photo_id">素材ID</option>
              <option value="photo_name">素材名称</option>
            </select>
            <div className="relative flex-1 min-w-0">
              <Search className="w-4 h-4 text-[var(--text-muted)] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => {
                  setSearchQuery(e.target.value);
                  setPage(1);
                }}
                placeholder={
                  searchField === "photo_id"
                    ? "输入素材ID（精确/前缀匹配）"
                    : "输入素材名称（模糊搜索）"
                }
                className="w-full h-full pl-9 pr-3 py-2 bg-transparent text-sm text-[var(--text-main)] placeholder:text-[var(--text-muted)]/70 focus:outline-none"
              />
            </div>
          </div>

          <select
            value={filterPackaged}
            onChange={(e) => {
              setFilterPackaged(e.target.value);
              setPage(1);
            }}
            className="flex-1 min-w-[135px] px-3 py-2 rounded-xl theme-select text-sm cursor-pointer"
          >
            <option value="">包装状态：全部</option>
            <option value="packaging">包装中</option>
            <option value="packaged">已包装</option>
            <option value="unpackaged">未包装</option>
          </select>

          <select
            value={filterRename}
            onChange={(e) => {
              setFilterRename(e.target.value);
              setPage(1);
            }}
            className="flex-1 min-w-[145px] px-3 py-2 rounded-xl theme-select text-sm cursor-pointer"
          >
            <option value="">金牛标签状态：全部</option>
            <option value="none">未打标</option>
            <option value="pending">打标中</option>
            <option value="success">已打标</option>
            <option value="failed">打标失败</option>
          </select>

          <select
            value={filterVisibility}
            onChange={(e) => {
              setFilterVisibility(e.target.value);
              setPage(1);
            }}
            className="flex-1 min-w-[135px] px-3 py-2 rounded-xl theme-select text-sm cursor-pointer"
          >
            <option value="">视频可见性：全部</option>
            <option value="public">公开可见</option>
            <option value="hidden">仅自己可见</option>
            <option value="unknown">未知</option>
          </select>

          <DateRangePicker
            startDate={filterImportStartDate}
            endDate={filterImportEndDate}
            onChange={(s, e) => {
              setFilterImportStartDate(s);
              setFilterImportEndDate(e);
              setPage(1);
            }}
            maxDays={null}
            prefix="导入时间"
            placeholder="导入时间：全部"
            className="flex-1 min-w-[210px]"
          />

          <button
            ref={colConfigBtnRef}
            type="button"
            onClick={() => setColConfigOpen((prev) => !prev)}
            className={`relative w-10 h-10 shrink-0 inline-flex items-center justify-center rounded-xl theme-btn-secondary cursor-pointer ${
              colConfigOpen ? "border-[var(--accent-1)] text-[var(--accent-1)]" : ""
            }`}
            aria-label="列设置"
            title={`自定义列显示与顺序（当前显示 ${visibleColumns.length}/${orderedColumns.length} 列）`}
          >
            <SlidersHorizontal className="w-[18px] h-[18px]" />
            {colPrefs.hidden.length > 0 && (
              <span className="absolute top-1.5 right-1.5 w-2 h-2 rounded-full bg-[var(--accent-1)]" />
            )}
          </button>

          {colConfigOpen &&
            colConfigPos &&
            createPortal(
              <div
                ref={colConfigPopoverRef}
                style={{ top: colConfigPos.top, right: colConfigPos.right }}
                className="fixed z-[200] w-72 rounded-2xl border border-[var(--border-strong)] bg-[var(--modal-bg)] shadow-2xl p-3 space-y-2.5"
              >
                <div className="flex items-center justify-between gap-2 pb-2 border-b border-[var(--border-subtle)]">
                  <div>
                    <div className="text-xs font-bold text-[var(--text-main)]">
                      自定义台账列
                    </div>
                    <div className="text-[11px] text-[var(--text-muted)]">
                      勾选显示/隐藏，拖拽或点箭头调整列顺序
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={resetLedgerColumnPrefs}
                    className="inline-flex items-center gap-1 text-[11px] text-[var(--accent-1)] hover:underline cursor-pointer shrink-0"
                  >
                    <RotateCcw className="w-3 h-3" />
                    恢复默认
                  </button>
                </div>

                <div className="max-h-72 overflow-y-auto space-y-1 pr-0.5">
                  {orderedColumns.map((col, idx) => {
                    const isVisible = !colPrefs.hidden.includes(col.key);
                    const isLastVisible = isVisible && visibleColumns.length <= 1;
                    const isDragOver = dragOverColKey === col.key && draggingColKey !== col.key;
                    return (
                      <div
                        key={`cfg-col-${col.key}`}
                        draggable
                        onDragStart={(e) => {
                          setDraggingColKey(col.key);
                          e.dataTransfer.effectAllowed = "move";
                          e.dataTransfer.setData("text/plain", col.key);
                        }}
                        onDragOver={(e) => {
                          e.preventDefault();
                          if (draggingColKey && draggingColKey !== col.key) {
                            setDragOverColKey(col.key);
                          }
                        }}
                        onDrop={(e) => {
                          e.preventDefault();
                          if (draggingColKey) {
                            reorderLedgerColumn(draggingColKey, col.key);
                          }
                          setDraggingColKey(null);
                          setDragOverColKey(null);
                        }}
                        onDragEnd={() => {
                          setDraggingColKey(null);
                          setDragOverColKey(null);
                        }}
                        className={`flex items-center justify-between gap-2 px-2 py-1.5 rounded-xl border text-xs transition-colors ${
                          isDragOver
                            ? "border-[var(--accent-1)] bg-[var(--accent-1)]/10"
                            : "border-transparent hover:bg-[var(--surface-hover)]"
                        }`}
                      >
                        <div className="flex items-center gap-2 min-w-0 flex-1">
                          <GripVertical className="w-3.5 h-3.5 text-[var(--text-muted)] cursor-grab shrink-0" />
                          <label className="flex items-center gap-2 min-w-0 flex-1 cursor-pointer">
                            <input
                              type="checkbox"
                              checked={isVisible}
                              disabled={isLastVisible}
                              onChange={() => toggleLedgerColumnVisible(col.key)}
                              className="w-3.5 h-3.5 rounded accent-[var(--accent-1)] cursor-pointer disabled:opacity-50"
                            />
                            <span
                              className={`truncate ${
                                isVisible
                                  ? "text-[var(--text-main)] font-medium"
                                  : "text-[var(--text-muted)] line-through"
                              }`}
                            >
                              {col.label}
                            </span>
                          </label>
                        </div>

                        <div className="flex items-center gap-0.5 shrink-0">
                          <button
                            type="button"
                            disabled={idx === 0}
                            onClick={() => moveLedgerColumnStep(col.key, -1)}
                            className="p-1 rounded hover:bg-[var(--surface-inset)] text-[var(--text-muted)] hover:text-[var(--text-main)] disabled:opacity-30 cursor-pointer"
                            title="上移一列"
                          >
                            <ArrowUp className="w-3 h-3" />
                          </button>
                          <button
                            type="button"
                            disabled={idx === orderedColumns.length - 1}
                            onClick={() => moveLedgerColumnStep(col.key, 1)}
                            className="p-1 rounded hover:bg-[var(--surface-inset)] text-[var(--text-muted)] hover:text-[var(--text-main)] disabled:opacity-30 cursor-pointer"
                            title="下移一列"
                          >
                            <ArrowDown className="w-3 h-3" />
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>,
              document.body
            )}
        </div>
      </GlassCard>

      {/* Batch Action Bar */}
      {selectedPhotoIds.size > 0 && (
        <GlassCard className="px-4 py-3 flex items-center justify-between gap-3 flex-wrap border-[var(--accent-1)]/40">
          <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text-main)]">
            <CheckSquare className="w-4 h-4 text-[var(--accent-1)]" />
            已选择 {selectedPhotoIds.size} 条素材
          </div>
          <div className="flex items-center gap-2 flex-wrap">
            <PermissionGate perm={PERMS.ORDER_CREATE}>
              <button
                type="button"
                onClick={() => void openBatchPkgModal()}
                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg theme-btn-primary text-xs font-semibold cursor-pointer"
              >
                <PackagePlus className="w-3.5 h-3.5" />
                批量包装下单
              </button>
            </PermissionGate>
            <button
              type="button"
              onClick={handleBatchCopyShortUrls}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg theme-btn-secondary text-xs font-medium cursor-pointer"
            >
              <Copy className="w-3.5 h-3.5" />
              批量复制短链
            </button>
            <PermissionGate perm={PERMS.MATERIAL_UPDATE}>
              <button
                type="button"
                onClick={openBatchMetaModal}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg theme-btn-secondary text-xs font-medium cursor-pointer"
              >
                <Edit3 className="w-3.5 h-3.5" />
                批量设置品牌/账户
              </button>
              <button
                type="button"
                onClick={() => void handleBatchRefreshShortUrls()}
                disabled={batchRefreshing}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg theme-btn-secondary text-xs font-medium disabled:opacity-50 cursor-pointer"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${batchRefreshing ? "animate-spin" : ""}`} />
                {batchRefreshing ? "刷新中..." : "批量刷新短链"}
              </button>
            </PermissionGate>
            <PermissionGate perm={PERMS.MATERIAL_DELETE}>
              <button
                type="button"
                onClick={() => setDeleteTargets(selectedMaterials)}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border badge-rose text-xs font-semibold hover:brightness-105 cursor-pointer"
              >
                <Trash2 className="w-3.5 h-3.5" />
                批量删除
              </button>
            </PermissionGate>
            <button
              type="button"
              onClick={() => setSelectedPhotoIds(new Set())}
              className="px-2.5 py-1.5 rounded-lg text-xs text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
            >
              取消选择
            </button>
          </div>
        </GlassCard>
      )}

      {/* Ledger Table */}
      <GlassCard data-tour="materials-table" className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="theme-table-head text-xs">
                <th className="py-3.5 pl-4 pr-2 w-10">
                  <input
                    type="checkbox"
                    checked={allPageSelected}
                    onChange={toggleSelectAllPage}
                    aria-label="全选当前页素材"
                    className="w-4 h-4 rounded border-[var(--border-strong)] accent-[var(--accent-1)] cursor-pointer"
                  />
                </th>
                {visibleColumns.map((col) => {
                  const isDragOver = dragOverColKey === col.key && draggingColKey !== col.key;
                  const isDragging = draggingColKey === col.key;
                  const isRight = col.key === "actions";
                  return (
                    <th
                      key={`th-${col.key}`}
                      draggable
                      onDragStart={(e) => {
                        setDraggingColKey(col.key);
                        e.dataTransfer.effectAllowed = "move";
                        e.dataTransfer.setData("text/plain", col.key);
                      }}
                      onDragOver={(e) => {
                        e.preventDefault();
                        if (draggingColKey && draggingColKey !== col.key) {
                          setDragOverColKey(col.key);
                        }
                      }}
                      onDrop={(e) => {
                        e.preventDefault();
                        if (draggingColKey) {
                          reorderLedgerColumn(draggingColKey, col.key);
                        }
                        setDraggingColKey(null);
                        setDragOverColKey(null);
                      }}
                      onDragEnd={() => {
                        setDraggingColKey(null);
                        setDragOverColKey(null);
                      }}
                      title="按住拖动可调整列顺序"
                      className={`${col.thClass} whitespace-nowrap select-none cursor-grab active:cursor-grabbing transition-colors ${
                        isDragging ? "opacity-50" : ""
                      } ${
                        isDragOver
                          ? "border-l-2 border-[var(--accent-1)] bg-[var(--accent-1)]/10"
                          : ""
                      }`}
                    >
                      <div
                        className={`inline-flex items-center gap-1 whitespace-nowrap group/th ${
                          isRight ? "justify-end w-full" : ""
                        }`}
                      >
                        <GripVertical className="w-3 h-3 text-[var(--text-muted)]/60 group-hover/th:text-[var(--accent-1)] shrink-0" />
                        <span>{col.label}</span>
                      </div>
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)] text-sm">
              {loading && materials.length === 0 ? (
                <tr>
                  <td
                    colSpan={visibleColumns.length + 1}
                    className="py-12 text-center text-[var(--text-muted)]"
                  >
                    加载素材台账中...
                  </td>
                </tr>
              ) : materials.length === 0 ? (
                <tr>
                  <td
                    colSpan={visibleColumns.length + 1}
                    className="py-12 text-center text-[var(--text-muted)]"
                  >
                    暂无素材记录，可点击右上角「批量查短链 / 录入素材」或「从金牛视频库挑选导入」添加
                  </td>
                </tr>
              ) : (
                materials.map((m) => {
                  const isSelected = selectedPhotoIds.has(m.photo_id);
                  const renderLedgerCell = (colKey: LedgerColumnKey) => {
                    switch (colKey) {
                      case "video":
                        return (
                          <td
                            key={`cell-${m.id}-video`}
                            className="py-2.5 px-3 w-16"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <VideoPreviewCell
                              photoId={m.photo_id}
                              photoName={m.photo_name}
                              coverUrl={m.cover_url}
                              videoUrl={m.video_url}
                              onRequestRefreshMedia={(pid) => void handleRequestRefreshMedia(pid)}
                              onOpenModal={() =>
                                setVideoModalMat({
                                  photo_id: m.photo_id,
                                  photo_name: m.photo_name,
                                  cover_url: m.cover_url,
                                  video_url: m.video_url,
                                })
                              }
                            />
                          </td>
                        );
                      case "photo_id":
                        return (
                          <td
                            key={`cell-${m.id}-photo_id`}
                            className="py-3.5 px-4 font-mono text-xs text-[var(--accent-1)] whitespace-nowrap font-semibold"
                          >
                            <div className="inline-flex items-center gap-1.5">
                              <span>{m.photo_id}</span>
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void navigator.clipboard.writeText(m.photo_id);
                                  showToast("素材ID已复制", "info");
                                }}
                                className="p-0.5 rounded hover:bg-[var(--surface-hover)] text-[var(--text-muted)] hover:text-[var(--accent-1)] cursor-pointer"
                                title="复制素材ID"
                              >
                                <Copy className="w-3 h-3" />
                              </button>
                            </div>
                          </td>
                        );
                      case "photo_name":
                        return (
                          <td key={`cell-${m.id}-photo_name`} className="py-3.5 px-4 max-w-[220px]">
                            <div className="flex items-center gap-1.5 min-w-0">
                              <TruncatedText
                                text={m.photo_name}
                                className="text-[var(--text-main)] flex-1 min-w-0"
                              />
                            </div>
                          </td>
                        );
                      case "brand_account":
                        return (
                          <td
                            key={`cell-${m.id}-brand_account`}
                            className="py-3.5 px-4 whitespace-nowrap"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <div
                              className="flex items-center gap-1.5 flex-wrap"
                              title={
                                m.oauth_account_name
                                  ? `关联账户：${m.oauth_account_name}`
                                  : undefined
                              }
                            >
                              {m.brand_name && (
                                <span className="text-[11px] px-2 py-0.5 rounded-full border badge-violet font-medium">
                                  {m.brand_name}
                                </span>
                              )}
                              {m.spu_name ? (
                                <span className="text-[11px] px-2 py-0.5 rounded-full border badge-sky">
                                  {m.spu_name}
                                </span>
                              ) : (
                                <span className="text-[11px] text-[var(--text-muted)]">
                                  {m.brand_name ? "未关联商品" : "—"}
                                </span>
                              )}
                            </div>
                          </td>
                        );
                      case "short_url":
                        return (
                          <td key={`cell-${m.id}-short_url`} className="py-3.5 px-4 max-w-[210px]">
                            {m.short_url ? (
                              <div className="flex items-center gap-1.5 min-w-0">
                                <div
                                  className="flex-1 min-w-0 cursor-pointer"
                                  title="Ctrl+左键在新标签页打开"
                                  onClick={(e) => {
                                    if (e.ctrlKey || e.metaKey) {
                                      e.preventDefault();
                                      e.stopPropagation();
                                      window.open(m.short_url!, "_blank", "noopener,noreferrer");
                                    }
                                  }}
                                >
                                  <TruncatedText
                                    text={m.short_url}
                                    className="text-xs text-[var(--text-secondary)] hover:text-[var(--accent-1)] transition-colors block"
                                  />
                                </div>
                                <button
                                  type="button"
                                  onClick={(e) => copyShortUrl(e, m.short_url)}
                                  className="p-1 rounded hover:bg-[var(--surface-hover)] text-[var(--accent-1)] shrink-0 cursor-pointer"
                                  title="复制短链"
                                >
                                  <Copy className="w-3.5 h-3.5" />
                                </button>
                                <PermissionGate perm={PERMS.MATERIAL_UPDATE}>
                                  <button
                                    type="button"
                                    onClick={(e) => void handleRefreshShortUrl(e, m.photo_id)}
                                    disabled={refreshingUrlId === m.photo_id}
                                    className="p-1 rounded hover:bg-[var(--surface-hover)] text-[var(--text-muted)] hover:text-[var(--text-main)] shrink-0 cursor-pointer"
                                    title="强制刷新短链"
                                  >
                                    <RefreshCw
                                      className={`w-3.5 h-3.5 ${
                                        refreshingUrlId === m.photo_id ? "animate-spin" : ""
                                      }`}
                                    />
                                  </button>
                                </PermissionGate>
                              </div>
                            ) : (
                              <PermissionGate
                                perm={PERMS.MATERIAL_UPDATE}
                                fallback={
                                  <span className="text-xs text-[var(--text-muted)]">未获取</span>
                                }
                              >
                                <button
                                  type="button"
                                  onClick={(e) => void handleRefreshShortUrl(e, m.photo_id)}
                                  className="text-xs text-[var(--accent-1)] hover:underline cursor-pointer"
                                >
                                  点击获取短链
                                </button>
                              </PermissionGate>
                            )}
                          </td>
                        );
                      case "packaging_status":
                        return (
                          <td key={`cell-${m.id}-packaging_status`} className="py-3.5 px-4 min-w-[180px]">
                            {(() => {
                              const tot = m.order_total_count ?? 0;
                              const succ = m.order_success_count ?? 0;
                              const proc = m.order_processing_count ?? 0;
                              const fail = m.order_failed_count ?? 0;
                              const completedKindMap = m.completed_kind_totals || {};
                              const completedKindEntries = sortPackagingKindEntries(
                                Object.entries(completedKindMap).filter(
                                  ([k, n]) => k === "text_comment" || n > 0
                                )
                              );
                              if (tot === 0 && !m.is_packaged) {
                                return <StatusBadge variant="slate">未包装</StatusBadge>;
                              }
                              const isPackagedStatus = proc === 0 && (m.is_packaged || succ > 0);
                              const statusBadge =
                                proc > 0 ? (
                                  <StatusBadge variant="sky">包装中</StatusBadge>
                                ) : isPackagedStatus ? (
                                  <StatusBadge variant="emerald">已包装</StatusBadge>
                                ) : (
                                  <StatusBadge variant="rose">下单异常</StatusBadge>
                                );
                              return (
                                <div className="space-y-1">
                                  <div className="flex items-center gap-1.5 flex-wrap">
                                    {statusBadge}
                                    <span className="text-[11px] text-[var(--text-muted)] whitespace-nowrap">
                                      共{tot}单 · 成{succ}
                                      {fail > 0 ? ` · 败${fail}` : ""}
                                    </span>
                                  </div>
                                  {isPackagedStatus && completedKindEntries.length > 0 && (
                                    <div className="flex items-center gap-1 flex-wrap">
                                      {completedKindEntries.map(([k, n]) => (
                                        <span
                                          key={k}
                                          className="text-[10px] px-1.5 py-0.5 rounded border border-[var(--border-subtle)] bg-[var(--surface-inset)] text-[var(--text-secondary)] whitespace-nowrap"
                                        >
                                          {getPackagingKindLabel(k)} {n}条
                                        </span>
                                      ))}
                                    </div>
                                  )}
                                </div>
                              );
                            })()}
                          </td>
                        );
                      case "rename_status":
                        return (
                          <td key={`cell-${m.id}-rename_status`} className="py-3.5 px-4 whitespace-nowrap">
                            <div className="flex items-center gap-1.5">
                              <RenameStatusBadge
                                status={m.rename_status}
                                tier={m.rename_tier_used}
                              />
                              {m.rename_status === "failed" && (
                                <PermissionGate perm={PERMS.RENAME_EXECUTE}>
                                  <button
                                    type="button"
                                    onClick={(e) => void handleRetryRename(e, m.photo_id)}
                                    disabled={retryingRenameId === m.photo_id}
                                    className="p-1 rounded border badge-rose hover:brightness-105 cursor-pointer"
                                    title="重试打标「已包装」"
                                  >
                                    <Tag className="w-3 h-3" />
                                  </button>
                                </PermissionGate>
                              )}
                            </div>
                          </td>
                        );
                      case "visibility_status":
                        return (
                          <td key={`cell-${m.id}-visibility_status`} className="py-3.5 px-4 whitespace-nowrap">
                            <VisibilityStatusBadge status={m.visibility_status} />
                          </td>
                        );
                      case "metrics": {
                        const ms = m.metrics_snapshot;
                        return (
                          <td
                            key={`cell-${m.id}-metrics`}
                            className="py-3.5 px-4 whitespace-nowrap text-xs"
                            title={
                              ms
                                ? `消耗 ¥${Number(ms.cost_total ?? 0).toFixed(2)} | GMV ¥${Number(ms.gmv ?? 0).toFixed(2)} | ROI ${Number(ms.roi ?? 0).toFixed(2)} | 订单 ${ms.order_count ?? 0} | 曝光 ${ms.impressions ?? 0} | 点击 ${ms.clicks ?? 0} | CTR ${Number(ms.ctr ?? 0).toFixed(2)}% | CVR ${Number(ms.cvr ?? 0).toFixed(2)}% | CPM ¥${Number(ms.cpm ?? 0).toFixed(2)} | 3s完播 ${Number(ms.play_3s_rate ?? 0).toFixed(2)}% | 5s完播 ${Number(ms.play_5s_rate ?? 0).toFixed(2)}% | 完播 ${Number(ms.play_end_rate ?? 0).toFixed(2)}%${ms.start_date && ms.end_date ? ` (${ms.start_date} ~ ${ms.end_date})` : ""}${m.metrics_updated_at ? ` · 更新于 ${formatDateTime(m.metrics_updated_at)}` : ""}`
                                : "暂无投放指标快照"
                            }
                          >
                            {ms ? (
                              <div className="space-y-0.5 leading-tight">
                                <div className="font-semibold text-[var(--text-main)] tabular-nums">
                                  消耗 ¥{Number(ms.cost_total ?? 0).toFixed(2)}
                                </div>
                                <div className="text-[11px] text-[var(--text-muted)] tabular-nums">
                                  GMV ¥{Number(ms.gmv ?? 0).toFixed(2)} · ROI {Number(ms.roi ?? 0).toFixed(2)}
                                </div>
                              </div>
                            ) : (
                              <span className="text-[var(--text-muted)]">—</span>
                            )}
                          </td>
                        );
                      }
                      case "created_at":
                        return (
                          <td
                            key={`cell-${m.id}-created_at`}
                            className="py-3.5 px-4 whitespace-nowrap text-xs text-[var(--text-secondary)] font-mono"
                          >
                            {formatDateTime(m.created_at)}
                          </td>
                        );
                      case "actions":
                        return (
                          <td
                            key={`cell-${m.id}-actions`}
                            className="py-3.5 px-4 text-right whitespace-nowrap"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <div className="inline-flex items-center gap-1.5">
                              <PermissionGate perm={PERMS.ORDER_CREATE}>
                                <button
                                  type="button"
                                  onClick={(e) => void openWorkbench(e, m)}
                                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-semibold theme-btn-primary cursor-pointer"
                                >
                                  <PackagePlus className="w-3.5 h-3.5" />
                                  去包装
                                </button>
                              </PermissionGate>
                              <button
                                type="button"
                                onClick={() => setDrawerMaterial(m)}
                                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium theme-btn-secondary cursor-pointer"
                              >
                                <Layers className="w-3.5 h-3.5" />
                                订单明细
                              </button>
                              <PermissionGate perm={PERMS.MATERIAL_DELETE}>
                                <button
                                  type="button"
                                  onClick={() => setDeleteTargets([m])}
                                  className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--tone-rose-text)] hover:bg-[var(--badge-rose-bg)] cursor-pointer"
                                  title="删除素材"
                                >
                                  <Trash2 className="w-3.5 h-3.5" />
                                </button>
                              </PermissionGate>
                            </div>
                          </td>
                        );
                    }
                  };
                  return (
                    <tr
                      key={m.id}
                      onClick={() => {
                        if (selectedPhotoIds.size > 0) {
                          toggleSelectPhotoId(m.photo_id);
                        } else {
                          setDrawerMaterial(m);
                        }
                      }}
                      className={`hover:bg-[var(--surface-hover)] cursor-pointer transition-colors ${
                        isSelected ? "bg-[var(--accent-1)]/5" : ""
                      }`}
                    >
                      <td
                        className="py-3.5 pl-4 pr-2 w-10"
                        onClick={(e) => e.stopPropagation()}
                      >
                        <input
                          type="checkbox"
                          checked={isSelected}
                          onChange={() => toggleSelectPhotoId(m.photo_id)}
                          aria-label={`选择素材 ${m.photo_id}`}
                          className="w-4 h-4 rounded border-[var(--border-strong)] accent-[var(--accent-1)] cursor-pointer"
                        />
                      </td>
                      {visibleColumns.map((col) => renderLedgerCell(col.key))}
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        {/* Pagination (Always visible) */}
        <div className="px-4 py-3 border-t border-[var(--border-subtle)] flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs text-[var(--text-muted)]">
          <div className="flex items-center gap-3 flex-wrap">
            <span>
              共 {total} 条素材 · 第 {page} / {totalPages} 页
            </span>
            <select
              value={pageSize}
              onChange={(e) => {
                setPageSize(Number(e.target.value));
                setPage(1);
              }}
              className="px-2 py-1 rounded-lg theme-select text-xs cursor-pointer"
            >
              <option value={10}>10 条/页</option>
              <option value={20}>20 条/页</option>
              <option value={50}>50 条/页</option>
              <option value={100}>100 条/页</option>
            </select>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={page <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              className="px-3 py-1 rounded-lg theme-btn-secondary disabled:opacity-40 cursor-pointer"
            >
              上一页
            </button>
            <button
              type="button"
              disabled={page >= totalPages}
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              className="px-3 py-1 rounded-lg theme-btn-secondary disabled:opacity-40 cursor-pointer"
            >
              下一页
            </button>
          </div>
        </div>
      </GlassCard>
        </>
      ) : activeTab === "orders" ? (
        <div className="space-y-4">
          {/* Order Center Filter Bar */}
          <GlassCard className="p-4">
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3 items-center">
              <div className="lg:col-span-2 flex items-center gap-2">
                <select
                  value={orderSearchField}
                  onChange={(e) => {
                    setOrderSearchField(e.target.value as OrderSearchField);
                    setOrdersPage(1);
                  }}
                  className="px-2.5 py-2 rounded-xl theme-select text-xs shrink-0 cursor-pointer"
                >
                  <option value="photo_id">素材ID</option>
                  <option value="photo_name">素材昵称</option>
                  <option value="order_no">外部单号</option>
                </select>
                <div className="relative flex-1">
                  <Search className="w-4 h-4 text-[var(--text-muted)] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
                  <input
                    type="text"
                    value={orderSearch}
                    onChange={(e) => {
                      setOrderSearch(e.target.value);
                      setOrdersPage(1);
                    }}
                    placeholder={
                      orderSearchField === "photo_id"
                        ? "输入素材ID（精确/前缀匹配）"
                        : orderSearchField === "photo_name"
                        ? "输入素材昵称关键词..."
                        : "输入嗨创单号或客户单号..."
                    }
                    className="w-full pl-9 pr-3 py-2 rounded-xl theme-input text-sm"
                  />
                </div>
              </div>

              <select
                value={orderFilterType}
                onChange={(e) => {
                  setOrderFilterType(e.target.value);
                  setOrdersPage(1);
                }}
                className="px-3 py-2 rounded-xl theme-select text-sm cursor-pointer"
              >
                <option value="">包装类型：全部</option>
                {BUILTIN_PACKAGING_KINDS.map((k) => (
                  <option key={k.value} value={`kind:${k.value}`}>
                    {k.value === "image_comment" ? "图评" : k.label}
                  </option>
                ))}
                {orderFilterKindOptions.map((k) => (
                  <option key={k.value} value={`kind:${k.value}`}>
                    {k.label}
                  </option>
                ))}
                <option value="type:crude">全部嗨创订单 (crude)</option>
                <option value="type:refined">旧图评渠道 (refined)</option>
              </select>

              <select
                value={orderFilterStatus}
                onChange={(e) => {
                  setOrderFilterStatus(e.target.value);
                  setOrdersPage(1);
                }}
                className="px-3 py-2 rounded-xl theme-select text-sm cursor-pointer"
              >
                <option value="">订单状态：全部</option>
                <option value="processing">执行中</option>
                <option value="waiting_manual">待人工确认图评</option>
                <option value="abnormal">异常</option>
                <option value="completed">已完成</option>
                <option value="failed">下单失败</option>
              </select>

              <DateRangePicker
                startDate={orderFilterStartDate}
                endDate={orderFilterEndDate}
                onChange={(s, e) => {
                  setOrderFilterStartDate(s);
                  setOrderFilterEndDate(e);
                  setOrdersPage(1);
                }}
                maxDays={null}
                prefix="下单时间"
                placeholder="下单时间：全部"
                className="min-w-0"
              />

              <PermissionGate perm={PERMS.ORDER_CREATE}>
                <button
                  type="button"
                  onClick={() => void handleSyncAllOrders()}
                  disabled={syncingOrders}
                  className="inline-flex items-center justify-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-50 cursor-pointer"
                >
                  <RefreshCw className={`w-4 h-4 ${syncingOrders ? "animate-spin" : ""}`} />
                  {syncingOrders ? "刷新中..." : "刷新包装进度"}
                </button>
              </PermissionGate>
            </div>

            <div className="mt-2.5 flex items-center justify-between gap-2 flex-wrap">
              <button
                type="button"
                onClick={() => setOrderMoreFiltersOpen((v) => !v)}
                className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--accent-1)] cursor-pointer"
              >
                <SlidersHorizontal className="w-3.5 h-3.5 text-[var(--accent-1)]" />
                <span>更多筛选</span>
                {orderFilterSource !== "" && (
                  <span className="px-1.5 py-0.5 rounded-full text-[10px] border border-[var(--accent-1)]/40 bg-[var(--accent-1)]/15 text-[var(--accent-1)]">
                    已设 1 项
                  </span>
                )}
              </button>
            </div>

            {orderMoreFiltersOpen && (
              <div className="pt-3 mt-2.5 border-t border-[var(--border-subtle)] flex items-center gap-3 flex-wrap">
                <div className="flex items-center gap-2">
                  <label className="text-xs text-[var(--text-muted)] shrink-0">下单来源：</label>
                  <select
                    value={orderFilterSource}
                    onChange={(e) => {
                      setOrderFilterSource(e.target.value as "" | "auto" | "manual");
                      setOrdersPage(1);
                    }}
                    className="px-3 py-1.5 rounded-xl theme-select text-xs cursor-pointer"
                  >
                    <option value="">全部来源</option>
                    <option value="auto">自动化下单</option>
                    <option value="manual">手动下单</option>
                  </select>
                </div>
                {orderFilterSource !== "" && (
                  <button
                    type="button"
                    onClick={() => {
                      setOrderFilterSource("");
                      setOrdersPage(1);
                    }}
                    className="text-xs text-[var(--text-muted)] hover:text-[var(--tone-rose-text)] cursor-pointer"
                  >
                    重置筛选
                  </button>
                )}
              </div>
            )}
          </GlassCard>

          {/* Order Center List (Grouped by Material ID) */}
          {ordersLoading && orderGroups.length === 0 ? (
            <GlassCard className="p-12 text-center text-sm text-[var(--text-muted)]">
              加载包装订单中...
            </GlassCard>
          ) : orderGroups.length === 0 ? (
            <GlassCard className="p-12 text-center text-sm text-[var(--text-muted)]">
              当前条件下暂无包装订单记录
            </GlassCard>
          ) : (
            <div className="space-y-4">
              {orderGroups.map((grp) => {
                const isGroupExpanded = expandedMaterialGroupIds.has(grp.material_id);
                const visibleOrders = isGroupExpanded ? grp.orders : grp.orders.slice(0, 3);
                const hiddenOrderCount = Math.max(0, grp.orders.length - 3);
                const kindEntries = sortPackagingKindEntries(
                  Object.entries(grp.packaging_kind_totals || {}).filter(
                    ([, n]) => n > 0
                  )
                );

                return (
                  <GlassCard key={grp.material_id} className="p-4 space-y-3">
                    {/* Material Group Summary Header */}
                    <div className="flex items-start justify-between gap-3 flex-wrap pb-3 border-b border-[var(--border-subtle)]">
                      <div className="space-y-1.5 min-w-0 flex-1">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="inline-flex items-center gap-1.5 text-xs px-2 py-0.5 rounded bg-[var(--surface-alt)] border border-[var(--border-subtle)] text-[var(--accent-1)] font-mono font-semibold">
                            <span>素材ID: {grp.photo_id}</span>
                            <button
                              type="button"
                              onClick={() => {
                                void navigator.clipboard.writeText(grp.photo_id);
                                showToast("素材ID已复制", "info");
                              }}
                              className="text-[var(--text-muted)] hover:text-[var(--accent-1)] cursor-pointer"
                              title="复制素材ID"
                            >
                              <Copy className="w-3 h-3" />
                            </button>
                          </span>
                          {grp.brand_name && (
                            <span className="text-[11px] px-2 py-0.5 rounded-full border badge-violet font-medium">
                              {grp.brand_name}
                            </span>
                          )}
                          {grp.oauth_account_name && (
                            <span className="text-[11px] px-2 py-0.5 rounded-full border badge-sky">
                              {grp.oauth_account_name}
                            </span>
                          )}
                          <RenameStatusBadge
                            status={grp.rename_status}
                            tier={grp.rename_tier_used}
                          />
                          {grp.rename_status === "failed" && (
                            <PermissionGate perm={PERMS.RENAME_EXECUTE}>
                              <button
                                type="button"
                                onClick={() => void handleRetryOrderRename(grp.photo_id)}
                                disabled={retryingRenameId === grp.photo_id}
                                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border badge-rose text-[11px] font-medium hover:brightness-105 disabled:opacity-50 cursor-pointer"
                                title="重试打标「已包装」"
                              >
                                <Tag className="w-3 h-3" />
                                {retryingRenameId === grp.photo_id ? "打标中..." : "重试打标"}
                              </button>
                            </PermissionGate>
                          )}
                        </div>
                        <TruncatedText
                          text={grp.photo_name || "未命名素材"}
                          className="text-sm font-bold text-[var(--text-main)] block max-w-2xl"
                        />
                      </div>

                      <div className="flex flex-col items-end gap-1.5 shrink-0">
                        <div className="flex items-center gap-2 text-xs flex-wrap">
                          <span className="text-[var(--text-muted)]">
                            共 <strong className="text-[var(--text-main)]">{grp.total_orders}</strong> 单
                          </span>
                          <span className="text-[var(--tone-emerald-text)] font-medium">
                            成功 {grp.success_count}
                          </span>
                          {grp.processing_count > 0 && (
                            <span className="text-[var(--tone-sky-text)] font-medium">
                              执行中 {grp.processing_count}
                            </span>
                          )}
                          <span className="text-[var(--tone-rose-text)] font-medium">
                            失败 {grp.failed_count}
                          </span>
                        </div>
                        {kindEntries.length > 0 && (
                          <div className="flex items-center gap-1.5 flex-wrap justify-end">
                            {kindEntries.map(([k, n]) => (
                              <span
                                key={k}
                                className="text-[11px] px-2 py-0.5 rounded border border-[var(--border-subtle)] bg-[var(--surface-inset)] text-[var(--text-main)]"
                              >
                                {getPackagingKindLabel(k)} {n}条
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>

                    {/* Child Orders inside this Material Card */}
                    <div className="space-y-2.5">
                      {visibleOrders.map((order) => {
                        const totalNum = order.order_num || order.comment_count || 0;
                        const doneNum = order.order_end_num || 0;
                        const startNum = order.order_start_num || 0;
                        const completedNum =
                          totalNum > 0
                            ? Math.min(totalNum, Math.max(0, doneNum - startNum))
                            : Math.max(0, doneNum - startNum);
                        const progressPct =
                          totalNum > 0 && completedNum > 0
                            ? Math.min(100, Math.round((completedNum / totalNum) * 100))
                            : 0;
                        const primaryLabel =
                          order.goods_display_name ||
                          getPackagingKindLabel(order.packaging_kind, order.package_type);
                        const rawCodeTitle =
                          order.order_code !== null && order.order_code !== undefined
                            ? `嗨创状态：${ORDER_CODE_LABELS[order.order_code] ?? `状态码 ${order.order_code}`}`
                            : undefined;
                        const isCommentOrder =
                          order.packaging_kind === "text_comment" ||
                          (order.comments_snapshot?.length || 0) > 0;
                        const showProgressBar =
                          order.package_type === "crude" &&
                          order.status !== "failed" &&
                          (isCommentOrder || order.packaging_kind === "like");
                        const isExpanded = expandedOrderIds.has(order.id);
                        const snapshotCount =
                          order.comments_snapshot?.length || order.comment_count || 0;

                        return (
                          <div
                            key={order.id}
                            className="rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] p-3.5 space-y-2.5"
                          >
                            <div className="flex items-start justify-between gap-3 flex-wrap">
                              <div className="flex items-center gap-2 flex-wrap">
                                <span className="text-xs font-mono font-bold text-[var(--text-muted)]">
                                  #{order.id}
                                </span>
                                <span
                                  className={`text-xs px-2.5 py-0.5 rounded-full font-medium border ${
                                    order.packaging_kind === "image_comment" ||
                                    order.package_type === "refined"
                                      ? "badge-crimson"
                                      : "badge-sky"
                                  }`}
                                  title={getPackagingKindLabel(
                                    order.packaging_kind,
                                    order.package_type
                                  )}
                                >
                                  {primaryLabel} × {totalNum}
                                </span>
                                {order.auto_rule_id != null && (
                                  <span
                                    className="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full font-semibold border badge-violet"
                                    title={
                                      order.auto_rule_name
                                        ? `自动化规则：${order.auto_rule_name}`
                                        : `自动化规则 #${order.auto_rule_id}`
                                    }
                                  >
                                    <Bot className="w-3 h-3" />
                                    自动化
                                  </span>
                                )}
                                <OrderStatusBadge status={order.status} title={rawCodeTitle} />
                                {order.status === "failed" &&
                                  (order.packaging_kind || "text_comment") === "text_comment" &&
                                  (order.comments_snapshot?.length || 0) > 0 && (
                                    <PermissionGate perm={PERMS.ORDER_CREATE}>
                                      <button
                                        type="button"
                                        disabled={retryingOrderIds.has(order.id)}
                                        onClick={() => void handleRetryFailedCommentOrder(order)}
                                        className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full theme-btn-secondary text-[11px] font-medium cursor-pointer disabled:opacity-50"
                                        title="按正常轮询查询金牛评论并比对本单快照（不会向嗨创重新下单）"
                                      >
                                        <RefreshCw
                                          className={`w-3 h-3 ${
                                            retryingOrderIds.has(order.id) ? "animate-spin" : ""
                                          }`}
                                        />
                                        {retryingOrderIds.has(order.id) ? "重试中..." : "重试"}
                                      </button>
                                    </PermissionGate>
                                  )}
                              </div>
                              <div className="text-[11px] font-mono text-[var(--text-muted)] text-right">
                                <div>嗨创单号: {order.yunyeka_order_id || order.customer_sn}</div>
                                <div className="mt-0.5">
                                  下单 {formatDateTime(order.created_at)}
                                  {order.completed_at || order.confirmed_at
                                    ? ` · 完成 ${formatDateTime(order.completed_at || order.confirmed_at)}`
                                    : ""}
                                </div>
                              </div>
                            </div>

                            {showProgressBar && (
                              <div className="space-y-1">
                                <div className="flex items-center justify-between text-xs">
                                  <span className="text-[var(--text-muted)]">
                                    落地进度：{completedNum} / {totalNum} 条
                                  </span>
                                  <span className="text-[var(--text-main)] font-medium">
                                    {progressPct}%
                                  </span>
                                </div>
                                <div className="h-1.5 rounded-full bg-[var(--surface)] border border-[var(--border-subtle)] overflow-hidden">
                                  <div
                                    className="h-full rounded-full bg-gradient-to-r from-[var(--accent-1)] to-[var(--accent-3)] transition-all duration-500"
                                    style={{ width: `${progressPct}%` }}
                                  />
                                </div>
                              </div>
                            )}

                            <ReplyProgressBar
                              order={order}
                              onOrderUpdated={() => void loadOrdersList()}
                            />

                            {order.error_message && (
                              <TruncatedText
                                text={`异常信息：${formatOrderErrorMessage(order.error_message)}`}
                                className="text-xs badge-rose border rounded-lg px-3 py-1.5 block"
                              />
                            )}

                            <div className="flex items-center justify-between gap-3 flex-wrap">
                              {(order.comments_snapshot?.length || 0) > 0 ? (
                                <button
                                  type="button"
                                  onClick={() => toggleOrderSnapshot(order.id)}
                                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg theme-btn-secondary text-xs font-medium cursor-pointer"
                                >
                                  <Sparkles className="w-3.5 h-3.5 text-[var(--accent-1)]" />
                                  查看评论快照 ({snapshotCount}条)
                                  {isExpanded ? (
                                    <ChevronUp className="w-3.5 h-3.5" />
                                  ) : (
                                    <ChevronDown className="w-3.5 h-3.5" />
                                  )}
                                </button>
                              ) : (
                                <div />
                              )}

                              <div className="flex items-center gap-2">
                                {order.package_type === "refined" && order.status === "waiting_manual" && (
                                  <PermissionGate perm={PERMS.ORDER_CREATE}>
                                    <button
                                      type="button"
                                      onClick={() => void handleConfirmRefinedOrder(order.id)}
                                      disabled={orderBusyId === order.id}
                                      className="inline-flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-semibold border badge-emerald hover:brightness-105 disabled:opacity-50 cursor-pointer"
                                    >
                                      <CheckCircle2 className="w-3.5 h-3.5" />
                                      {orderBusyId === order.id ? "处理中..." : "确认图评完成"}
                                    </button>
                                  </PermissionGate>
                                )}
                              </div>
                            </div>

                            {isExpanded && (
                              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] p-3 space-y-2.5">
                                <div className="flex items-center justify-between gap-2">
                                  <span className="text-xs font-semibold text-[var(--text-muted)]">
                                    评论文案快照（共 {order.comments_snapshot?.length || 0} 条）
                                  </span>
                                  {(order.comments_snapshot?.length || 0) > 0 && (
                                    <button
                                      type="button"
                                      onClick={() => copyCommentContents(order.comments_snapshot || [])}
                                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-medium theme-btn-secondary cursor-pointer"
                                    >
                                      <Copy className="w-3 h-3" />
                                      复制全部文案
                                    </button>
                                  )}
                                </div>
                                <div className="max-h-56 overflow-y-auto space-y-2 pr-1">
                                  {(order.comments_snapshot || []).map(
                                    (c: CommentSnapshotItem, cIdx: number) => (
                                      <div
                                        key={`${order.id}-snap-${cIdx}`}
                                        className="flex items-start gap-3 p-2.5 rounded-lg bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-xs"
                                      >
                                        <span className="text-[var(--text-muted)] font-mono shrink-0">
                                          {cIdx + 1}.
                                        </span>
                                        {c.image_path && (
                                          <button
                                            type="button"
                                            onClick={() => setLightboxImage(c.image_path ?? null)}
                                            className="shrink-0 rounded-lg overflow-hidden border border-[var(--border-subtle)] hover:border-[var(--accent-1)] transition-colors cursor-zoom-in"
                                            title="点击查看大图"
                                          >
                                            <AuthImage
                                              filename={c.image_path}
                                              className="w-12 h-12 object-cover"
                                            />
                                          </button>
                                        )}
                                        <div className="min-w-0 flex-1 space-y-1">
                                          {c.group_name && (
                                            <div>
                                              <span className="inline-flex items-center text-[10px] px-1.5 py-0.5 rounded border badge-slate">
                                                {c.group_name}
                                              </span>
                                            </div>
                                          )}
                                          <div className="text-[var(--text-main)] break-words leading-relaxed">
                                            {c.content}
                                          </div>
                                          {c.reply_content && (() => {
                                            const replyItem =
                                              order.reply_task?.items?.find(
                                                (ri) =>
                                                  (ri.comment_item_id != null &&
                                                    ri.comment_item_id === c.id) ||
                                                  ri.comment_content === c.content
                                              ) || null;
                                            return (
                                              <div className="flex items-center gap-1.5 flex-wrap">
                                                <span className="inline-flex items-center text-[11px] px-2 py-0.5 rounded border badge-amber break-all">
                                                  预设回复：{c.reply_content}
                                                </span>
                                                <CommentReplyStatusPill item={replyItem} />
                                              </div>
                                            );
                                          })()}
                                        </div>
                                      </div>
                                    )
                                  )}
                                </div>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>

                    {hiddenOrderCount > 0 && (
                      <div className="pt-2.5 mt-1 border-t border-dashed border-[var(--border-subtle)] flex justify-center">
                        <button
                          type="button"
                          onClick={() =>
                            setExpandedMaterialGroupIds((prev) => {
                              const next = new Set(prev);
                              if (next.has(grp.material_id)) next.delete(grp.material_id);
                              else next.add(grp.material_id);
                              return next;
                            })
                          }
                          className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl theme-btn-secondary text-xs font-medium cursor-pointer"
                        >
                          {isGroupExpanded ? (
                            <>
                              <ChevronUp className="w-3.5 h-3.5" />
                              收起该素材其余订单
                            </>
                          ) : (
                            <>
                              <ChevronDown className="w-3.5 h-3.5" />
                              查看更多（展开该素材其余 {hiddenOrderCount} 条订单，共 {grp.orders.length} 单）
                            </>
                          )}
                        </button>
                      </div>
                    )}
                  </GlassCard>
                );
              })}
            </div>
          )}

          {/* Orders Pagination (Always visible) */}
          <GlassCard className="px-4 py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs text-[var(--text-muted)]">
            <div className="flex items-center gap-3 flex-wrap">
              <span>
                共 {ordersTotal} 个素材 · 第 {ordersPage} /{" "}
                {Math.max(1, Math.ceil(ordersTotal / ordersPageSize))} 页
              </span>
              <select
                value={ordersPageSize}
                onChange={(e) => {
                  setOrdersPageSize(Number(e.target.value));
                  setOrdersPage(1);
                }}
                className="px-2 py-1 rounded-lg theme-select text-xs cursor-pointer"
              >
                <option value={10}>10 个/页</option>
                <option value={20}>20 个/页</option>
                <option value={50}>50 个/页</option>
                <option value={100}>100 个/页</option>
              </select>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={ordersPage <= 1}
                onClick={() => setOrdersPage((p) => Math.max(1, p - 1))}
                className="px-3 py-1 rounded-lg theme-btn-secondary disabled:opacity-40 cursor-pointer"
              >
                上一页
              </button>
              <button
                type="button"
                disabled={ordersPage >= Math.max(1, Math.ceil(ordersTotal / ordersPageSize))}
                onClick={() =>
                  setOrdersPage((p) =>
                    Math.min(Math.max(1, Math.ceil(ordersTotal / ordersPageSize)), p + 1)
                  )
                }
                className="px-3 py-1 rounded-lg theme-btn-secondary disabled:opacity-40 cursor-pointer"
              >
                下一页
              </button>
            </div>
          </GlassCard>
        </div>
      ) : null}

      {activeTab === "automation" && (
        <AutoPackagingTab
          brandTree={brandTree}
          oauthAccounts={oauthAccounts}
          goodsMappings={goodsMappings}
          groups={groups}
          yunyekaInfo={yunyekaInfo}
          onRefreshPackagingDeps={loadPackagingDeps}
          onOrdersCreated={async () => {
            await Promise.all([loadMaterials(), loadActiveOrderCount()]);
          }}
          refreshSignal={automationRefreshTick}
        />
      )}

      {/* Batch Lookup Modal (2-step Preview -> Confirm Import) */}
      <Modal
        open={lookupOpen}
        onClose={() => setLookupOpen(false)}
        title="批量查询短链与素材信息"
        maxWidthClass={lookupStep === "preview" ? "max-w-3xl" : "max-w-xl"}
      >
        {lookupStep === "input" ? (
          <form onSubmit={handlePreviewLookup} className="space-y-4">
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div>
                <label className="block text-xs text-[var(--text-muted)] mb-1">
                  所属品牌
                </label>
                <select
                  value={lookupBrandId}
                  onChange={(e) => {
                    const nextBrand = e.target.value;
                    setLookupBrandId(nextBrand);
                    setLookupSpuId("");
                    const nextAccs = accountsForBrand(nextBrand);
                    const firstValid = nextAccs.find((a) => a.status !== "expired");
                    setLookupAccountId(firstValid ? String(firstValid.id) : "");
                  }}
                  disabled={!isSuperAdmin && brandTree.length === 1}
                  className="w-full px-3 py-2 rounded-xl theme-select text-sm disabled:opacity-75"
                >
                  {brandTree.length > 1 && (
                    <option value="">全部品牌（显示所有授权账户）</option>
                  )}
                  {brandTree.length === 0 && <option value="">暂无可用品牌</option>}
                  {brandTree.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block text-xs text-[var(--text-muted)] mb-1">
                  关联账户 *
                </label>
                <select
                  value={lookupAccountId}
                  onChange={(e) => {
                    setLookupAccountId(e.target.value);
                    setLookupSpuId("");
                  }}
                  disabled={lookupAccountOptions.length === 0}
                  className="w-full px-3 py-2 rounded-xl theme-select text-sm disabled:opacity-60 cursor-pointer"
                >
                  {lookupAccountOptions.length === 0 ? (
                    <option value="">
                      {lookupBrandId ? "该品牌下暂无已授权快手账户" : "暂无已授权快手账户"}
                    </option>
                  ) : (
                    <>
                      {!lookupAccountId && <option value="">请选择有效关联账户</option>}
                      {lookupAccountOptions.map((acc) => (
                        <option
                          key={acc.id}
                          value={acc.id}
                          disabled={acc.status === "expired"}
                        >
                          {acc.account_name}
                          {acc.status === "expired" ? " [已过期，请先续期]" : ""}
                        </option>
                      ))}
                    </>
                  )}
                </select>
              </div>
              <div>
                <label className="block text-xs text-[var(--text-muted)] mb-1">
                  关联商品 <span className="text-rose-400">*</span>
                </label>
                <select
                  value={lookupSpuId}
                  onChange={(e) => setLookupSpuId(e.target.value)}
                  disabled={!effectiveLookupBrandIdStr || lookupSpuOptions.length === 0}
                  className="w-full px-3 py-2 rounded-xl theme-select text-sm disabled:opacity-60 cursor-pointer"
                >
                  <option value="">
                    {!effectiveLookupBrandIdStr
                      ? "请先选择品牌或账户"
                      : lookupSpuOptions.length === 0
                      ? "该品牌暂无商品（请先在品牌商品管理中添加）"
                      : "请选择关联商品"}
                  </option>
                  {lookupSpuOptions.map((spu) => (
                    <option key={spu.id} value={spu.id}>
                      {spu.name}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1.5">
                素材ID 列表（多个素材ID换行输入）*
              </label>
              <textarea
                rows={5}
                value={lookupInput}
                onChange={(e) => {
                  setLookupInput(e.target.value);
                  if (lookupMissingIds.length > 0) setLookupMissingIds([]);
                }}
                placeholder={"5210102037620120644\n5255700980991658289"}
                className="w-full px-3.5 py-2.5 rounded-xl theme-input text-sm font-mono"
              />
            </div>

            {lookupMissingIds.length > 0 && (
              <div className="flex items-start gap-2.5 p-3 rounded-xl border border-amber-500/40 bg-amber-500/10 text-xs text-[var(--tone-amber-text)]">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <div className="space-y-1">
                  <div className="font-semibold">
                    以下 {lookupMissingIds.length} 个素材 ID 在当前关联账户的视频库中不存在或无权查看：
                  </div>
                  <div className="font-mono break-all">
                    {lookupMissingIds.join("、")}
                  </div>
                </div>
              </div>
            )}

            <div className="flex justify-end gap-2.5">
              <button
                type="button"
                onClick={() => setLookupOpen(false)}
                className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
              >
                取消
              </button>
              <button
                type="submit"
                disabled={lookupPreviewLoading || !lookupAccountId}
                className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60 cursor-pointer"
              >
                {lookupPreviewLoading ? "查询视频信息中..." : "查询素材信息"}
              </button>
            </div>
          </form>
        ) : (
          <div className="space-y-4">
            {lookupMissingIds.length > 0 && (
              <div className="flex items-start gap-2.5 p-3 rounded-xl border border-amber-500/40 bg-amber-500/10 text-xs text-[var(--tone-amber-text)]">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <div>
                  以下 {lookupMissingIds.length} 个素材 ID 未在当前账户视频库查到，已自动忽略：
                  <span className="font-mono ml-1">{lookupMissingIds.join("、")}</span>
                </div>
              </div>
            )}
            <div className="flex items-center justify-between text-xs text-[var(--text-muted)]">
              <span>
                共查询 {lookupPreviewItems.length} 条素材 · 请勾选需要入库并获取短链的视频
              </span>
              <span>已选 {lookupPreviewSelected.size} 条</span>
            </div>

            <div className="max-h-80 overflow-y-auto rounded-xl border border-[var(--border-subtle)] divide-y divide-[var(--border-subtle)] bg-[var(--surface-inset)]">
              {lookupPreviewItems.map((item) => {
                const checked = lookupPreviewSelected.has(item.photo_id);
                return (
                  <label
                    key={item.photo_id}
                    className={`flex items-center gap-3 p-3 cursor-pointer hover:bg-[var(--surface-hover)] transition-colors ${
                      checked ? "bg-[var(--accent-1)]/5" : ""
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => {
                        setLookupPreviewSelected((prev) => {
                          const next = new Set(prev);
                          if (next.has(item.photo_id)) next.delete(item.photo_id);
                          else next.add(item.photo_id);
                          return next;
                        });
                      }}
                      className="w-4 h-4 rounded accent-[var(--accent-1)] shrink-0 cursor-pointer"
                    />
                    {item.cover_url ? (
                      <img
                        src={item.cover_url}
                        alt={item.photo_name || item.photo_id}
                        className="w-12 h-16 rounded-lg object-cover border border-[var(--border-subtle)] shrink-0 bg-black/20"
                      />
                    ) : (
                      <div className="w-12 h-16 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface)] flex items-center justify-center shrink-0">
                        <Film className="w-4 h-4 text-[var(--text-muted)]" />
                      </div>
                    )}
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="text-sm font-medium text-[var(--text-main)] truncate">
                          {item.photo_name || "未命名视频"}
                        </span>
                        {!item.found_in_esp && (
                          <span className="text-[10px] px-1.5 py-0.5 rounded border badge-amber shrink-0">
                            未在当前账户视频库查到
                          </span>
                        )}
                        <span
                          className={`text-[10px] px-1.5 py-0.5 rounded border shrink-0 ${
                            item.is_packaged ? "badge-emerald" : "badge-slate"
                          }`}
                        >
                          {item.is_packaged ? "已包装" : "未包装"}
                        </span>
                        {item.already_in_ledger && (
                          <span className="text-[10px] px-1.5 py-0.5 rounded border badge-sky shrink-0">
                            已在台账
                          </span>
                        )}
                      </div>
                      <div className="text-xs font-mono text-[var(--text-muted)] flex items-center gap-3 flex-wrap">
                        <span>素材ID: {item.photo_id}</span>
                        {item.duration && <span>时长: {item.duration}s</span>}
                        {item.has_short_url && (
                          <span className="text-[var(--tone-emerald-text)]">已缓存短链</span>
                        )}
                      </div>
                    </div>
                  </label>
                );
              })}
            </div>

            {lookupProgress && (
              <div className="space-y-1.5 pt-1">
                <div className="flex items-center justify-between text-xs text-[var(--text-muted)]">
                  <span>
                    正在入库并获取短链：已完成 {lookupProgress.done} / {lookupProgress.total} 条
                  </span>
                  <span className="font-medium text-[var(--text-main)]">
                    {Math.round((lookupProgress.done / Math.max(1, lookupProgress.total)) * 100)}%
                  </span>
                </div>
                <div className="h-1.5 rounded-full bg-[var(--surface-inset)] border border-[var(--border-subtle)] overflow-hidden">
                  <div
                    className="h-full rounded-full bg-gradient-to-r from-[var(--accent-1)] to-[var(--accent-3)] transition-all duration-300"
                    style={{
                      width: `${Math.round(
                        (lookupProgress.done / Math.max(1, lookupProgress.total)) * 100
                      )}%`,
                    }}
                  />
                </div>
              </div>
            )}

            <div className="flex justify-between gap-2.5 pt-1">
              <button
                type="button"
                onClick={() => setLookupStep("input")}
                disabled={lookupLoading}
                className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
              >
                返回修改
              </button>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setLookupOpen(false)}
                  disabled={lookupLoading}
                  className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
                >
                  取消
                </button>
                <button
                  type="button"
                  onClick={() => void handleConfirmPreviewImport()}
                  disabled={lookupLoading || lookupPreviewSelected.size === 0}
                  className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60 cursor-pointer"
                >
                  {lookupLoading
                    ? "入库并获取短链中..."
                    : `确认入库并获取短链 (${lookupPreviewSelected.size})`}
                </button>
              </div>
            </div>
          </div>
        )}
      </Modal>

      {/* ESP Video Library Import Modal */}
      <Modal
        open={espModalOpen}
        onClose={() => setEspModalOpen(false)}
        title="从金牛视频库挑选导入"
        maxWidthClass="max-w-4xl"
      >
        <div className="space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                所属品牌 *
              </label>
              <select
                value={espBrandId}
                onChange={(e) => {
                  const nextBrand = e.target.value;
                  setEspBrandId(nextBrand);
                  setEspSpuId("");
                  const scoped = accountsForBrand(nextBrand);
                  const firstValid = scoped.find((a) => a.status !== "expired");
                  const nextAcc = firstValid ? String(firstValid.id) : "";
                  setEspAccountId(nextAcc);
                  setEspPage(1);
                  if (nextAcc) {
                    void loadEspLibrary({
                      accountId: nextAcc,
                      brandId: nextBrand,
                      pageNum: 1,
                    });
                  } else {
                    setEspItems([]);
                    setEspTotal(0);
                  }
                }}
                disabled={!isSuperAdmin && brandTree.length === 1}
                className="w-full px-3 py-2 rounded-xl theme-select text-sm disabled:opacity-75"
              >
                {brandTree.length > 1 && <option value="">请选择入库品牌 *</option>}
                {brandTree.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                关联账户 *
              </label>
              <select
                value={espAccountId}
                onChange={(e) => {
                  const nextAcc = e.target.value;
                  setEspAccountId(nextAcc);
                  setEspPage(1);
                  void loadEspLibrary({ accountId: nextAcc, pageNum: 1 });
                }}
                disabled={espAccountOptions.length === 0}
                className="w-full px-3 py-2 rounded-xl theme-select text-sm cursor-pointer disabled:opacity-60"
              >
                {espAccountOptions.length === 0 ? (
                  <option value="">该品牌下暂无已授权快手账户</option>
                ) : (
                  <>
                    {!espAccountId && <option value="">请选择有效关联账户</option>}
                    {espAccountOptions.map((acc) => (
                      <option
                        key={acc.id}
                        value={acc.id}
                        disabled={acc.status === "expired"}
                      >
                        {acc.account_name}
                        {acc.brand_name ? ` (${acc.brand_name})` : " (通用)"}
                        {acc.status === "expired" ? " [已过期，请先续期]" : ""}
                      </option>
                    ))}
                  </>
                )}
              </select>
            </div>
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                关联商品（SPU）
              </label>
              <select
                value={espSpuId}
                onChange={(e) => setEspSpuId(e.target.value)}
                disabled={!espBrandId || espSpuOptions.length === 0}
                className="w-full px-3 py-2 rounded-xl theme-select text-sm cursor-pointer disabled:opacity-60"
              >
                <option value="">
                  {!espBrandId
                    ? "请先选择入库品牌"
                    : espSpuOptions.length === 0
                    ? "该品牌暂无商品（仅可用通用分组）"
                    : "暂不指定商品（可选）"}
                </option>
                {espSpuOptions.map((spu) => (
                  <option key={spu.id} value={spu.id}>
                    {spu.name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="flex flex-col md:flex-row md:items-center gap-2.5">
            <div className="flex items-center gap-2 shrink-0">
              <span className="text-xs text-[var(--text-muted)] whitespace-nowrap">创建时间</span>
              <DateRangePicker
                startDate={espStartDate}
                endDate={espEndDate}
                onChange={(s, e) => {
                  setEspStartDate(s);
                  setEspEndDate(e);
                  setEspPage(1);
                  if (espAccountId) {
                    void loadEspLibrary({ startDate: s, endDate: e, pageNum: 1 });
                  }
                }}
              />
            </div>
            <div className="relative flex-1 min-w-0">
              <Search className="w-4 h-4 text-[var(--text-muted)] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
              <input
                type="text"
                value={espQuery}
                onChange={(e) => setEspQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    setEspPage(1);
                    void loadEspLibrary({ pageNum: 1 });
                  }
                }}
                placeholder="输入素材名称关键词或完整素材ID搜索..."
                className="w-full pl-9 pr-3 py-2 rounded-xl theme-input text-sm"
              />
            </div>
            <button
              type="button"
              onClick={() => {
                setEspPage(1);
                void loadEspLibrary({ pageNum: 1 });
              }}
              disabled={espLoading || !espAccountId}
              className="px-4 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-50 cursor-pointer shrink-0"
            >
              {espLoading ? "查询中..." : "查询视频库"}
            </button>
          </div>

          <div className="max-h-80 overflow-y-auto rounded-xl border border-[var(--border-subtle)] divide-y divide-[var(--border-subtle)] bg-[var(--surface-inset)]">
            {espLoading ? (
              <div className="py-12 text-center text-xs text-[var(--text-muted)]">
                正在读取磁力金牛视频库...
              </div>
            ) : espItems.length === 0 ? (
              <div className="py-12 text-center text-xs text-[var(--text-muted)]">
                当前条件下暂无视频素材，请切换广告主或放宽时间范围
              </div>
            ) : (
              espItems.map((item) => {
                const checked = espSelectedIds.has(item.photo_id);
                return (
                  <label
                    key={item.photo_id}
                    className={`flex items-center gap-3 p-3 cursor-pointer hover:bg-[var(--surface-hover)] transition-colors ${
                      checked ? "bg-[var(--accent-1)]/5" : ""
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => {
                        setEspSelectedIds((prev) => {
                          const next = new Set(prev);
                          if (next.has(item.photo_id)) next.delete(item.photo_id);
                          else next.add(item.photo_id);
                          return next;
                        });
                      }}
                      className="w-4 h-4 rounded accent-[var(--accent-1)] shrink-0 cursor-pointer"
                    />
                    {item.cover_url ? (
                      <img
                        src={item.cover_url}
                        alt={item.photo_name || item.photo_id}
                        className="w-12 h-16 rounded-lg object-cover border border-[var(--border-subtle)] shrink-0 bg-black/20"
                      />
                    ) : (
                      <div className="w-12 h-16 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface)] flex items-center justify-center shrink-0">
                        <Film className="w-4 h-4 text-[var(--text-muted)]" />
                      </div>
                    )}
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="text-sm font-medium text-[var(--text-main)] truncate">
                          {item.photo_name || "未命名视频"}
                        </span>
                        {item.already_in_ledger && (
                          <span className="text-[10px] px-1.5 py-0.5 rounded border badge-emerald shrink-0">
                            已在台账
                          </span>
                        )}
                        {item.photo_tag.map((tag) => (
                          <span
                            key={tag}
                            className="text-[10px] px-1.5 py-0.5 rounded border badge-sky shrink-0"
                          >
                            {tag}
                          </span>
                        ))}
                      </div>
                      <div className="text-xs font-mono text-[var(--text-muted)] flex items-center gap-3 flex-wrap">
                        <span>素材ID: {item.photo_id}</span>
                        {item.duration && <span>时长: {item.duration}s</span>}
                        {formatCreateTime(item.create_time) && (
                          <span>创建: {formatCreateTime(item.create_time)}</span>
                        )}
                      </div>
                    </div>
                  </label>
                );
              })
            )}
          </div>

          <div className="flex items-center justify-between gap-3 flex-wrap pt-1">
            <div className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
              <span>共 {espTotal} 条 · 第 {espPage} 页</span>
              <button
                type="button"
                disabled={espPage <= 1 || espLoading}
                onClick={() => {
                  const p = Math.max(1, espPage - 1);
                  setEspPage(p);
                  void loadEspLibrary({ pageNum: p });
                }}
                className="px-2.5 py-1 rounded-lg theme-btn-secondary disabled:opacity-40 cursor-pointer"
              >
                上一页
              </button>
              <button
                type="button"
                disabled={espPage * 20 >= espTotal || espLoading}
                onClick={() => {
                  const p = espPage + 1;
                  setEspPage(p);
                  void loadEspLibrary({ pageNum: p });
                }}
                className="px-2.5 py-1 rounded-lg theme-btn-secondary disabled:opacity-40 cursor-pointer"
              >
                下一页
              </button>
            </div>

            <div className="flex items-center gap-2.5">
              <button
                type="button"
                onClick={() => setEspModalOpen(false)}
                className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
              >
                取消
              </button>
              <button
                type="button"
                onClick={() => void handleImportFromEsp()}
                disabled={espImporting || espSelectedIds.size === 0}
                className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-50 cursor-pointer"
              >
                {espImporting ? "导入同步中..." : `导入已选素材 (${espSelectedIds.size})`}
              </button>
            </div>
          </div>
        </div>
      </Modal>

      {/* Batch Meta Modal */}
      <Modal
        open={batchMetaOpen}
        onClose={() => setBatchMetaOpen(false)}
        title={`批量设置素材归属 · 已选 ${selectedPhotoIds.size} 条`}
      >
        <form onSubmit={handleSaveBatchMeta} className="space-y-4">
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              所属品牌
            </label>
            <select
              value={batchMetaBrandId}
              onChange={(e) => {
                setBatchMetaBrandId(e.target.value);
                setBatchMetaSpuId("");
                setBatchMetaAccountId("");
              }}
              disabled={!isSuperAdmin && brandTree.length <= 1}
              className="w-full px-3 py-2 rounded-xl theme-select text-sm disabled:opacity-75"
            >
              <option value="">保持各自原品牌不变</option>
              {brandTree.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              关联账户
            </label>
            <select
              value={batchMetaAccountId}
              onChange={(e) => setBatchMetaAccountId(e.target.value)}
              disabled={!batchMetaBrandId}
              className="w-full px-3 py-2 rounded-xl theme-select text-sm disabled:opacity-60"
            >
              <option value="">清空/不限账户</option>
              {batchMetaAccountOptions.map((acc) => (
                <option key={acc.id} value={acc.id}>
                  {acc.account_name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              关联商品（SPU）
            </label>
            <select
              value={batchMetaSpuId}
              onChange={(e) => setBatchMetaSpuId(e.target.value)}
              disabled={!batchMetaBrandId}
              className="w-full px-3 py-2 rounded-xl theme-select text-sm disabled:opacity-60"
            >
              <option value="">
                {!batchMetaBrandId ? "请先选择所属品牌" : "清空/不限商品"}
              </option>
              {batchMetaSpuOptions.map((spu) => (
                <option key={spu.id} value={spu.id}>
                  {spu.name}
                </option>
              ))}
            </select>
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={() => setBatchMetaOpen(false)}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={savingBatchMeta}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60 cursor-pointer"
            >
              {savingBatchMeta ? "保存中..." : "确认批量更新"}
            </button>
          </div>
        </form>
      </Modal>

      {/* Delete Confirmation Modal */}
      <Modal
        open={deleteTargets.length > 0}
        onClose={() => !deleting && setDeleteTargets([])}
        title={deleteTargets.length > 1 ? `确认批量删除 ${deleteTargets.length} 条素材` : "确认删除素材"}
      >
        <div className="space-y-4">
          {deleteTargets.some((m) => m.package_count > 0) && (
            <div className="flex items-start gap-2.5 p-3.5 rounded-xl border border-rose-500/40 bg-rose-500/10 text-xs text-[var(--tone-rose-text)]">
              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
              <div className="space-y-1">
                <div className="font-semibold">
                  警告：所选素材中有 {deleteTargets.filter((m) => m.package_count > 0).length} 条已存在历史包装订单记录！
                </div>
                <div>
                  删除素材会同时清除其关联的包装订单与评论快照明细，且无法恢复。请确认仅在清理测试数据或废弃素材时执行。
                </div>
              </div>
            </div>
          )}
          <div className="text-sm text-[var(--text-secondary)]">
            即将删除以下素材记录：
            <div className="mt-2 max-h-36 overflow-y-auto space-y-1 rounded-xl bg-[var(--surface-inset)] p-2.5 text-xs font-mono">
              {deleteTargets.map((m) => (
                <div key={m.photo_id} className="flex items-center justify-between gap-2">
                  <span className="truncate">
                    {m.photo_id} {m.photo_name ? `· ${m.photo_name}` : ""}
                  </span>
                  {m.package_count > 0 && (
                    <span className="text-[10px] px-1.5 py-0.5 rounded badge-amber shrink-0">
                      已包装 {m.package_count} 次
                    </span>
                  )}
                </div>
              ))}
            </div>
          </div>
          <div className="flex justify-end gap-2.5">
            <button
              type="button"
              disabled={deleting}
              onClick={() => setDeleteTargets([])}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="button"
              disabled={deleting}
              onClick={() => void handleConfirmDelete()}
              className="px-5 py-2 rounded-xl border badge-rose text-sm font-semibold hover:brightness-105 disabled:opacity-60 cursor-pointer"
            >
              {deleting ? "删除中..." : "确认删除"}
            </button>
          </div>
        </div>
      </Modal>

      {/* Packaging Workbench Modal (v2 Multi-Mode Combo) */}
      <Modal
        open={Boolean(pkgMaterial)}
        onClose={() => !submittingOrder && setPkgMaterial(null)}
        title={`一站式包装工作台 · 素材ID ${pkgMaterial?.photo_id || ""}`}
        maxWidthClass="max-w-4xl"
      >
        {pkgMaterial && (() => {
          const checkedMappings = selectedModeKeys
            .filter((k) => k !== RESERVED_IMAGE_MODE_KEY)
            .map((k) => ({
              key: k,
              gm: goodsMappings.find((m) => `goods:${m.goods_id}` === k) || null,
            }))
            .filter((x): x is { key: string; gm: YunyekaGoodsMapping } => Boolean(x.gm));

          const hasImageCommentChecked =
            selectedModeKeys.includes(RESERVED_IMAGE_MODE_KEY) ||
            checkedMappings.some(({ gm }) => gm.packaging_kind === "image_comment");

          let totalEstimatedCost = 0;
          let hasAnyModeError = false;
          const modeValidations: Record<string, { error: string | null; count: number; cost: number }> = {};

          for (const { key, gm } of checkedMappings) {
            if (gm.packaging_kind === "image_comment") continue;
            const cfg = modeConfigs[key] || getInitialModeConfig(gm);
            if (gm.requires_comments) {
              const rawEntries = Object.entries(cfg.allocations);
              const hasEmptyAlloc = rawEntries.some(([, c]) => parsePositiveInt(c) < 1);
              const allocEntries = rawEntries
                .map(([gid, c]) => [gid, parsePositiveInt(c)] as const)
                .filter(([, c]) => c > 0);
              const requestedTotal = allocEntries.reduce((s, [, c]) => s + c, 0);
              let err: string | null = null;
              let effectiveQty = 0;
              if (rawEntries.length === 0) {
                err = "请至少勾选一个评论分组并设置抽评数量";
              } else if (hasEmptyAlloc) {
                err = "请为已勾选的评论分组填写大于 0 的数量";
              } else if (!cfg.preview) {
                err =
                  requestedTotal > 200
                    ? "单次抽评总条数不能超过 200 条"
                    : validateModeOrderCount(gm, requestedTotal) ||
                      "请先点击「智能抽评预览」确认本次评论内容";
              } else if (cfg.preview.items.length === 0) {
                err = "抽评结果为空，请调整分组或重新抽评";
              } else {
                effectiveQty = cfg.preview.items.length;
                err = validateModeOrderCount(gm, effectiveQty);
              }
              const unitPrice = Number(gm.goods_price);
              const qtyForEst = cfg.preview ? cfg.preview.items.length : requestedTotal;
              const cost = !Number.isNaN(unitPrice) ? unitPrice * qtyForEst : 0;
              totalEstimatedCost += cost;
              if (err) hasAnyModeError = true;
              modeValidations[key] = { error: err, count: qtyForEst, cost };
            } else {
              const qty = parsePositiveInt(cfg.orderNum);
              const err = validateModeOrderCount(gm, cfg.orderNum);
              const unitPrice = Number(gm.goods_price);
              const cost = !Number.isNaN(unitPrice) ? unitPrice * qty : 0;
              totalEstimatedCost += cost;
              if (err) hasAnyModeError = true;
              modeValidations[key] = { error: err, count: qty, cost };
            }
          }

          const canSubmitCombo =
            selectedModeKeys.length > 0 &&
            !hasImageCommentChecked &&
            Boolean(pkgMaterial.short_url) &&
            !hasAnyModeError &&
            checkedMappings.length > 0 &&
            !submittingOrder;

          return (
            <div className="space-y-5">
              {/* Missing Short URL Alert Banner */}
              {!pkgMaterial.short_url && (
                <div className="flex items-center justify-between gap-3 p-3.5 rounded-xl border border-amber-500/40 bg-amber-500/10 text-xs text-[var(--tone-amber-text)]">
                  <div className="flex items-start gap-2.5">
                    <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                    <div>
                      <div className="font-semibold">当前素材尚未获取快手短链，无法提交包装下单</div>
                      <div className="opacity-85 mt-0.5">请先点击右侧按钮一键获取最新短链</div>
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => void handleRefreshPkgShortUrl()}
                    disabled={refreshingPkgShortUrl}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-amber-500 text-white font-semibold hover:brightness-105 disabled:opacity-50 shrink-0 cursor-pointer"
                  >
                    <RefreshCw
                      className={`w-3.5 h-3.5 ${refreshingPkgShortUrl ? "animate-spin" : ""}`}
                    />
                    {refreshingPkgShortUrl ? "获取中..." : "一键获取短链"}
                  </button>
                </div>
              )}

              {/* Material Overview */}
              <div className="rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] p-3.5 text-xs space-y-1.5">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-[var(--text-main)] font-semibold">
                    {pkgMaterial.photo_name || "未命名素材"}
                  </span>
                  {pkgMaterial.brand_name && (
                    <span className="text-[11px] px-2 py-0.5 rounded-full border badge-violet font-medium">
                      {pkgMaterial.brand_name}
                    </span>
                  )}
                  {pkgMaterial.oauth_account_name && (
                    <span className="text-[11px] px-2 py-0.5 rounded-full border badge-sky">
                      {pkgMaterial.oauth_account_name}
                    </span>
                  )}
                </div>
                <div className="text-[var(--text-muted)] break-all">
                  短链：{pkgMaterial.short_url || "尚未获取短链（请先获取短链）"}
                </div>
              </div>

              {/* Step 1: Multi-mode selection (no pre-selection) */}
              <div className="space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <label className="text-xs font-semibold text-[var(--text-muted)]">
                    选择本次包装方式（可自由组合多选，提交后每种方式生成独立包装订单）
                  </label>
                  <span className="text-xs text-[var(--text-muted)]">
                    已选 {selectedModeKeys.length} 种
                  </span>
                </div>

                {goodsMappings.length === 0 && (
                  <div className="rounded-xl border border-dashed border-[var(--border-subtle)] px-3.5 py-2.5 text-xs text-[var(--text-muted)]">
                    暂未配置嗨创商品，请先前往「系统与配置 → 嗨创商品配置」添加商品
                  </div>
                )}

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                  {goodsMappings.map((gm) => {
                    const key = `goods:${gm.goods_id}`;
                    const checked = selectedModeKeys.includes(key);
                    const kindLabel = getPackagingKindLabel(gm.packaging_kind);
                    const isReservedKind = gm.packaging_kind === "image_comment";
                    return (
                      <label
                        key={key}
                        className={`flex items-start gap-2.5 p-3 rounded-xl border transition-all cursor-pointer ${
                          checked
                            ? "border-[var(--accent-1)] bg-[var(--accent-1)]/5"
                            : "border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)]"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleSingleMode(key, gm)}
                          className="w-4 h-4 mt-0.5 rounded accent-[var(--accent-1)] shrink-0 cursor-pointer"
                        />
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex items-center gap-1.5 flex-wrap">
                            <span className="text-sm font-semibold text-[var(--text-main)] truncate">
                              {gm.display_name || gm.goods_name}
                            </span>
                            <span
                              className={`text-[10px] px-1.5 py-0.5 rounded-full border font-medium ${
                                isReservedKind ? "badge-crimson" : "badge-sky"
                              }`}
                            >
                              {kindLabel}
                            </span>
                            <span
                              className={`text-[10px] px-1.5 py-0.5 rounded-full border ${
                                gm.requires_comments ? "badge-amber" : "badge-emerald"
                              }`}
                            >
                              {gm.requires_comments ? "需要评论" : "仅需数量"}
                            </span>
                          </div>
                          <div className="text-[11px] text-[var(--text-muted)] flex items-center gap-2 flex-wrap">
                            <span>单价 ¥{gm.goods_price}</span>
                            <span>
                              范围 {gm.goods_min_num}~{gm.goods_max_num}
                            </span>
                            {gm.goods_beishu && gm.goods_beishu > 1 && (
                              <span>{gm.goods_beishu}的倍数</span>
                            )}
                          </div>
                        </div>
                      </label>
                    );
                  })}

                  {!hasConfiguredImageComment && (
                    <label
                      className={`flex items-start gap-2.5 p-3 rounded-xl border transition-all cursor-pointer ${
                        selectedModeKeys.includes(RESERVED_IMAGE_MODE_KEY)
                          ? "border-amber-500 bg-amber-500/10"
                          : "border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)]"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={selectedModeKeys.includes(RESERVED_IMAGE_MODE_KEY)}
                        onChange={() => toggleSingleMode(RESERVED_IMAGE_MODE_KEY)}
                        className="w-4 h-4 mt-0.5 rounded accent-[var(--accent-1)] shrink-0 cursor-pointer"
                      />
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span className="text-sm font-semibold text-[var(--text-main)]">
                            快手评论（开发中...）
                          </span>
                          <span className="text-[10px] px-1.5 py-0.5 rounded-full border badge-crimson">
                            图评
                          </span>
                          <span className="text-[10px] px-1.5 py-0.5 rounded-full border badge-amber">
                            需要评论
                          </span>
                        </div>
                        <div className="text-[11px] text-[var(--text-muted)]">
                          图评通道开发中，暂未启用下单
                        </div>
                      </div>
                    </label>
                  )}
                </div>
              </div>

              {/* Image Comment Guard Banner */}
              {hasImageCommentChecked && (
                <div className="flex items-center gap-2.5 p-3.5 rounded-xl border border-amber-500/40 bg-amber-500/10 text-xs text-[var(--tone-amber-text)]">
                  <AlertTriangle className="w-4 h-4 shrink-0" />
                  <span>{IMAGE_COMMENT_RESERVED_MSG}</span>
                </div>
              )}

              {/* Step 2: Per-mode configuration panels */}
              {selectedModeKeys.length === 0 ? (
                <div className="rounded-xl border border-dashed border-[var(--border-subtle)] py-8 text-center text-xs text-[var(--text-muted)]">
                  请先在上方勾选 1 种或多种包装方式以展开参数配置
                </div>
              ) : (
                <div className="space-y-4">
                  {checkedMappings
                    .filter(({ gm }) => gm.packaging_kind !== "image_comment")
                    .map(({ key, gm }) => {
                      const cfg = modeConfigs[key] || getInitialModeConfig(gm);
                      const valInfo = modeValidations[key];
                      const kindLabel = getPackagingKindLabel(gm.packaging_kind);

                      if (!gm.requires_comments) {
                        return (
                          <div
                            key={key}
                            className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-4 space-y-3"
                          >
                            <div className="flex items-center justify-between gap-2 flex-wrap">
                              <div className="flex items-center gap-2 flex-wrap">
                                <span className="text-sm font-bold text-[var(--text-main)]">
                                  {gm.display_name || gm.goods_name}
                                </span>
                                <span className="text-[11px] px-2 py-0.5 rounded-full border badge-sky">
                                  {kindLabel}
                                </span>
                                <span className="text-[11px] px-2 py-0.5 rounded-full border badge-emerald">
                                  仅需数量
                                </span>
                              </div>
                              <span
                                className={`text-xs font-medium ${
                                  pkgMaterial.short_url
                                    ? "text-[var(--tone-emerald-text)]"
                                    : "text-[var(--tone-amber-text)]"
                                }`}
                              >
                                {pkgMaterial.short_url ? "短链就绪" : "尚未获取短链"}
                              </span>
                            </div>

                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 items-center">
                              <div>
                                <label className="block text-xs text-[var(--text-muted)] mb-1">
                                  下单数量（范围 {gm.goods_min_num}~{gm.goods_max_num}
                                  {gm.goods_beishu && gm.goods_beishu > 1
                                    ? ` · ${gm.goods_beishu}的倍数`
                                    : ""}
                                  ）
                                </label>
                                <div className="flex items-center gap-1.5">
                                  <button
                                    type="button"
                                    onClick={() =>
                                      updateSingleModeOrderNum(
                                        key,
                                        Math.max(1, parsePositiveInt(cfg.orderNum) - (gm.goods_beishu || 1))
                                      )
                                    }
                                    className="w-9 h-9 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] text-sm font-bold text-[var(--text-main)] hover:bg-[var(--surface-hover)] cursor-pointer shrink-0"
                                  >
                                    -
                                  </button>
                                  <input
                                    type="number"
                                    min={1}
                                    max={gm.goods_max_num || 1000000}
                                    value={cfg.orderNum}
                                    onChange={(e) =>
                                      updateSingleModeOrderNum(key, parseEditableCountInput(e.target.value))
                                    }
                                    className="w-full px-3 py-2 text-center rounded-xl theme-input text-sm font-semibold"
                                  />
                                  <button
                                    type="button"
                                    onClick={() =>
                                      updateSingleModeOrderNum(
                                        key,
                                        parsePositiveInt(cfg.orderNum) + (gm.goods_beishu || 1)
                                      )
                                    }
                                    className="w-9 h-9 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] text-sm font-bold text-[var(--text-main)] hover:bg-[var(--surface-hover)] cursor-pointer shrink-0"
                                  >
                                    +
                                  </button>
                                </div>
                              </div>
                              <div className="text-xs text-[var(--text-muted)] sm:text-right space-y-1">
                                <div>
                                  小计费用：
                                  <strong className="text-[var(--accent-1)] ml-1">
                                    ¥{valInfo.cost.toFixed(2)}
                                  </strong>
                                </div>
                                {valInfo.error && (
                                  <div className="text-[var(--tone-rose-text)] font-medium">
                                    {valInfo.error}
                                  </div>
                                )}
                              </div>
                            </div>
                          </div>
                        );
                      }

                      // requires_comments === true panel
                      const rawAllocEntries = Object.entries(cfg.allocations);
                      const hasEmptyAlloc = rawAllocEntries.some(([, cnt]) => parsePositiveInt(cnt) < 1);
                      const allocList = rawAllocEntries
                        .map(([gid, cnt]) => ({ group_id: Number(gid), count: parsePositiveInt(cnt) }))
                        .filter((a) => a.count > 0);
                      const requestedTotal = allocList.reduce((s, a) => s + a.count, 0);
                      const requestedErr =
                        rawAllocEntries.length === 0
                          ? "请至少勾选一个评论分组并设置抽评数量"
                          : hasEmptyAlloc
                          ? "请为已勾选的评论分组填写大于 0 的数量"
                          : requestedTotal > 200
                          ? "单次抽评总条数不能超过 200 条"
                          : validateModeOrderCount(gm, requestedTotal);
                      const actualCountErr = cfg.preview
                        ? validateModeOrderCount(gm, cfg.preview.items.length)
                        : null;
                      const isPickingThis = pickingModeKey === key;

                      return (
                        <div
                          key={key}
                          className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-4 space-y-3.5"
                        >
                          <div className="flex items-center justify-between gap-2 flex-wrap">
                            <div className="flex items-center gap-2 flex-wrap">
                              <span className="text-sm font-bold text-[var(--text-main)]">
                                {gm.display_name || gm.goods_name}
                              </span>
                              <span className="text-[11px] px-2 py-0.5 rounded-full border badge-sky">
                                {kindLabel}
                              </span>
                              <span className="text-[11px] px-2 py-0.5 rounded-full border badge-amber">
                                需要评论
                              </span>
                            </div>
                            <div className="text-xs text-[var(--text-muted)]">
                              限制：{gm.goods_min_num}~{gm.goods_max_num} 条
                              {gm.goods_beishu && gm.goods_beishu > 1
                                ? ` · ${gm.goods_beishu}的倍数`
                                : ""}
                              {" · "}小计{" "}
                              <strong className="text-[var(--accent-1)]">
                                ¥{valInfo.cost.toFixed(2)}
                              </strong>
                            </div>
                          </div>

                          {/* Multi-group allocation list */}
                          <div className="space-y-1.5">
                            <div className="flex items-center justify-between text-xs text-[var(--text-muted)]">
                              <span>多分组配比抽评（仅展示本品牌本商品及通用分组）：</span>
                              <span>
                                计划总条数：
                                <strong className="text-[var(--text-main)] ml-1">
                                  {requestedTotal}
                                </strong>{" "}
                                条
                              </span>
                            </div>
                            {pkgMaterial.spu_id == null && (
                              <div className="text-[11px] text-[var(--text-muted)]">
                                当前素材暂未绑定商品，仅展示通用分组；如需使用指定商品分组，请先在台账「批量设置归属」绑定商品。
                              </div>
                            )}

                            {pkgCompatibleCrudeGroups.length === 0 ? (
                              <div className="rounded-xl border border-dashed border-[var(--border-subtle)] py-4 text-center text-xs text-[var(--text-muted)]">
                                暂无兼容的文评分组，请先前往「包装内容库」创建分组或为素材绑定对应商品
                              </div>
                            ) : (
                              <div className="max-h-48 overflow-y-auto rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] divide-y divide-[var(--border-subtle)]">
                                {pkgCompatibleCrudeGroups.map(({ group: g, priority }) => {
                                  const isChecked = g.id in cfg.allocations;
                                  const reqCnt = cfg.allocations[g.id] ?? "";
                                  const activeAvail = g.active_item_count ?? g.item_count ?? 0;
                                  const scopeLabel =
                                    g.spu_name ||
                                    (g.brand_id == null ? "全品牌通用" : "品牌通用");
                                  return (
                                    <div
                                      key={`${key}-grp-${g.id}`}
                                      className={`flex items-center justify-between gap-3 px-3 py-2 text-xs ${
                                        isChecked ? "bg-[var(--accent-1)]/5" : ""
                                      }`}
                                    >
                                      <label className="flex items-center gap-2.5 min-w-0 flex-1 cursor-pointer">
                                        <input
                                          type="checkbox"
                                          checked={isChecked}
                                          onChange={() => toggleSingleModeGroup(key, gm, g.id)}
                                          className="w-4 h-4 rounded accent-[var(--accent-1)] shrink-0 cursor-pointer"
                                        />
                                        <div className="min-w-0 flex-1">
                                          <div className="flex items-center gap-1.5 flex-wrap">
                                            <span className="font-medium text-[var(--text-main)] truncate">
                                              {g.name}
                                            </span>
                                            <span className="text-[10px] px-1.5 py-0.5 rounded border badge-slate">
                                              {scopeLabel}
                                            </span>
                                            {priority === 1 && (
                                              <span className="text-[10px] px-1.5 py-0.5 rounded border badge-emerald">
                                                ★ 本商品
                                              </span>
                                            )}
                                          </div>
                                        </div>
                                      </label>
                                      <div className="flex items-center gap-2.5 shrink-0">
                                        <span
                                          className={`text-[11px] ${
                                            activeAvail === 0
                                              ? "text-[var(--tone-rose-text)]"
                                              : "text-[var(--text-muted)]"
                                          }`}
                                        >
                                          可用 {activeAvail} 条
                                        </span>
                                        {isChecked && (
                                          <div className="flex items-center gap-1">
                                            <button
                                              type="button"
                                              onClick={() =>
                                                updateSingleModeGroupCount(
                                                  key,
                                                  gm,
                                                  g.id,
                                                  Math.max(1, parsePositiveInt(reqCnt) - 1)
                                                )
                                              }
                                              className="w-6 h-6 rounded border border-[var(--border-subtle)] bg-[var(--surface-alt)] text-xs font-bold hover:bg-[var(--surface-hover)] cursor-pointer"
                                            >
                                              -
                                            </button>
                                            <input
                                              type="number"
                                              min={1}
                                              max={200}
                                              value={reqCnt}
                                              onChange={(e) =>
                                                updateSingleModeGroupCount(
                                                  key,
                                                  gm,
                                                  g.id,
                                                  parseEditableCountInput(e.target.value)
                                                )
                                              }
                                              className="w-14 px-1.5 py-0.5 text-center rounded border border-[var(--border-subtle)] bg-[var(--input-bg)] text-xs font-semibold text-[var(--text-main)]"
                                            />
                                            <button
                                              type="button"
                                              onClick={() =>
                                                updateSingleModeGroupCount(
                                                  key,
                                                  gm,
                                                  g.id,
                                                  Math.min(200, parsePositiveInt(reqCnt) + 1)
                                                )
                                              }
                                              className="w-6 h-6 rounded border border-[var(--border-subtle)] bg-[var(--surface-alt)] text-xs font-bold hover:bg-[var(--surface-hover)] cursor-pointer"
                                            >
                                              +
                                            </button>
                                          </div>
                                        )}
                                      </div>
                                    </div>
                                  );
                                })}
                              </div>
                            )}

                            {requestedErr && (
                              <div className="text-xs text-[var(--tone-rose-text)] font-medium">
                                {requestedErr}
                              </div>
                            )}
                          </div>

                          {/* Smart Pick Controls */}
                          <div className="flex items-center justify-between gap-3 flex-wrap">
                            <div className="flex items-center gap-2">
                              <button
                                type="button"
                                onClick={() => void runModePickPreview(key, gm, false)}
                                disabled={
                                  isPickingThis || allocList.length === 0 || requestedTotal > 200
                                }
                                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-xs font-semibold disabled:opacity-50 cursor-pointer"
                              >
                                <Sparkles className="w-3.5 h-3.5 text-[var(--accent-1)]" />
                                {isPickingThis ? "抽评中..." : "智能抽评预览"}
                              </button>
                              {cfg.preview && (
                                <button
                                  type="button"
                                  onClick={() => void runModePickPreview(key, gm, true)}
                                  disabled={isPickingThis}
                                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-xs font-medium text-[var(--accent-1)] cursor-pointer"
                                >
                                  <Shuffle className="w-3.5 h-3.5" />
                                  换一批
                                </button>
                              )}
                            </div>

                            {cfg.preview && (
                              <div className="flex items-center gap-2 text-xs flex-wrap">
                                <span className="text-[var(--text-muted)]">
                                  实抽{" "}
                                  <strong className="text-[var(--text-main)]">
                                    {cfg.preview.items.length}
                                  </strong>{" "}
                                  条
                                </span>
                                <StatusBadge variant="emerald">
                                  未使用新评 {cfg.preview.fresh_count} 条
                                </StatusBadge>
                                {cfg.preview.reused_count > 0 && (
                                  <StatusBadge variant="amber">
                                    历史回填 {cfg.preview.reused_count} 条
                                  </StatusBadge>
                                )}
                              </div>
                            )}
                          </div>

                          {/* Group Shortages Amber Warning */}
                          {cfg.preview?.group_shortages &&
                            cfg.preview.group_shortages.length > 0 && (
                              <div className="flex items-start gap-2.5 p-3 rounded-xl border border-amber-500/40 bg-amber-500/10 text-xs text-[var(--tone-amber-text)]">
                                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                                <div className="space-y-1">
                                  <div className="font-semibold">部分分组可用评论不足，已按可用上限抽取：</div>
                                  {cfg.preview.group_shortages.map((s) => (
                                    <div key={s.group_id}>
                                      {s.group_name}: 请求 {s.requested} 条，可用 {s.available} 条，实抽{" "}
                                      {s.picked} 条
                                    </div>
                                  ))}
                                </div>
                              </div>
                            )}

                          {/* Final actual count validation */}
                          {cfg.preview && actualCountErr && (
                            <div className="text-xs text-[var(--tone-rose-text)] font-medium bg-rose-500/10 border border-rose-500/30 rounded-lg px-3 py-2">
                              最终实抽校验不通过：{actualCountErr}（请调整分组配比或移除/补充后重新抽评）
                            </div>
                          )}

                          {/* Preview Items List */}
                          {cfg.preview && (
                            <div className="max-h-56 overflow-y-auto space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] p-3">
                              {cfg.preview.items.length === 0 ? (
                                <div className="text-center py-5 text-xs text-[var(--text-muted)]">
                                  所选分组暂无可用启用评论，请先前往「包装内容库」添加或重新抽评
                                </div>
                              ) : (
                                cfg.preview.items.map((item, idx) => {
                                  const swapKey = `${key}:${item.id}`;
                                  return (
                                    <div
                                      key={item.id}
                                      className="flex items-start gap-3 p-2.5 rounded-lg bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-xs"
                                    >
                                      <span className="text-[var(--text-muted)] font-mono shrink-0">
                                        {idx + 1}.
                                      </span>
                                      {item.image_path && (
                                        <button
                                          type="button"
                                          onClick={() => setLightboxImage(item.image_path ?? null)}
                                          className="shrink-0 rounded overflow-hidden border border-[var(--border-subtle)] hover:border-[var(--accent-1)] transition-colors cursor-zoom-in"
                                          title="点击查看大图"
                                        >
                                          <AuthImage
                                            filename={item.image_path}
                                            className="w-10 h-10 object-cover"
                                          />
                                        </button>
                                      )}
                                      <div className="min-w-0 flex-1 space-y-1">
                                        {item.group_name && (
                                          <div>
                                            <span className="inline-flex items-center text-[10px] px-1.5 py-0.5 rounded border badge-slate">
                                              {item.group_name}
                                            </span>
                                          </div>
                                        )}
                                        <div className="text-[var(--text-main)] break-words">
                                          {item.content}
                                        </div>
                                        {item.reply_content && (
                                          <div>
                                            <span className="inline-flex items-center text-[11px] px-2 py-0.5 rounded border badge-amber break-all">
                                              预设回复：{item.reply_content}
                                            </span>
                                          </div>
                                        )}
                                      </div>
                                      <div className="flex items-center gap-1.5 shrink-0">
                                        <span className="text-[11px] text-[var(--text-muted)] mr-1">
                                          已用 {item.use_count} 次
                                        </span>
                                        <button
                                          type="button"
                                          onClick={() =>
                                            void handleSwapModePreviewItem(key, gm, item)
                                          }
                                          disabled={swappingCommentKey === swapKey}
                                          className="px-2 py-0.5 rounded border border-[var(--border-subtle)] bg-[var(--surface-alt)] hover:bg-[var(--surface-hover)] text-[11px] text-[var(--accent-1)] disabled:opacity-50 cursor-pointer"
                                          title={`仅从「${item.group_name || "当前分组"}」内随机换一条`}
                                        >
                                          {swappingCommentKey === swapKey ? "替换中" : "换一条"}
                                        </button>
                                        <button
                                          type="button"
                                          onClick={() =>
                                            handleRemoveModePreviewItem(key, item.id)
                                          }
                                          className="px-2 py-0.5 rounded border border-[var(--border-subtle)] bg-[var(--surface-alt)] hover:bg-[var(--badge-rose-bg)] text-[11px] text-[var(--text-muted)] hover:text-[var(--tone-rose-text)] cursor-pointer"
                                          title="移除此条评论"
                                        >
                                          移除
                                        </button>
                                      </div>
                                    </div>
                                  );
                                })
                              )}
                            </div>
                          )}
                        </div>
                      );
                    })}
                </div>
              )}

              {/* Bottom Totals Summary */}
              <div className="flex items-center justify-between gap-3 flex-wrap rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] px-4 py-3 text-xs">
                <div className="flex items-center gap-4 flex-wrap">
                  <span className="text-[var(--text-muted)]">
                    已选方式：
                    <strong className="text-[var(--text-main)] ml-1">
                      {selectedModeKeys.length} 种
                    </strong>
                  </span>
                  <span className="text-[var(--text-muted)]">
                    将生成独立订单：
                    <strong className="text-[var(--text-main)] ml-1">
                      {hasImageCommentChecked
                        ? 0
                        : checkedMappings.filter(({ gm }) => gm.packaging_kind !== "image_comment")
                            .length}{" "}
                      笔
                    </strong>
                  </span>
                  <span className="text-[var(--text-muted)]">
                    预估总费用：
                    <strong className="text-[var(--accent-1)] ml-1">
                      ¥{totalEstimatedCost.toFixed(2)}
                    </strong>
                  </span>
                </div>
                <span className="text-[var(--text-muted)]">
                  嗨创可用余额：
                  <strong className="text-[var(--text-main)] ml-1">
                    {formatBalance(yunyekaInfo?.userBalance)}
                  </strong>
                </span>
              </div>

              <div className="flex items-center justify-between gap-3 flex-wrap pt-2 border-t border-[var(--border-subtle)]">
                <label className="inline-flex items-center gap-2 text-xs text-[var(--text-secondary)] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={singleAutoReplyEnabled}
                    onChange={(e) => setSingleAutoReplyEnabled(e.target.checked)}
                    className="w-4 h-4 accent-[var(--accent-1)]"
                  />
                  评论订单完成后自动回复预设评论
                </label>
                <div className="flex justify-end gap-2.5">
                  <button
                    type="button"
                    disabled={submittingOrder}
                    onClick={() => setPkgMaterial(null)}
                    className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleSubmitOrder()}
                    disabled={!canSubmitCombo}
                    className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-50 cursor-pointer"
                  >
                    {hasImageCommentChecked
                      ? "图评渠道暂未启用"
                      : submittingOrder
                      ? "提交中..."
                      : `确认下单 (${checkedMappings.length} 笔)`}
                  </button>
                </div>
              </div>
            </div>
          );
        })()}
      </Modal>

      {/* Batch Packaging Modal (v2 Multi-Mode Batch) */}
      <Modal
        open={batchPkgOpen}
        onClose={() => !batchSubmitting && setBatchPkgOpen(false)}
        title={`批量包装下单 · 已选 ${batchPkgMaterials.length} 条素材`}
        maxWidthClass="max-w-4xl"
      >
        {(() => {
          const missingShortCount = batchPkgMaterials.filter((m) => !m.short_url).length;
          const batchCheckedMappings = batchSelectedModeKeys
            .filter((k) => k !== RESERVED_IMAGE_MODE_KEY)
            .map((k) => ({
              key: k,
              gm: goodsMappings.find((m) => `goods:${m.goods_id}` === k) || null,
            }))
            .filter((x): x is { key: string; gm: YunyekaGoodsMapping } => Boolean(x.gm));

          const hasBatchImageComment =
            batchSelectedModeKeys.includes(RESERVED_IMAGE_MODE_KEY) ||
            batchCheckedMappings.some(({ gm }) => gm.packaging_kind === "image_comment");

          let perMaterialCost = 0;
          let hasBatchModeError = false;
          const batchValidations: Record<
            string,
            {
              error: string | null;
              qty: number;
              costPerMaterial: number;
              shortages?: Array<{
                group_id: number;
                group_name: string;
                requested: number;
                available: number;
                pickable: number;
              }>;
            }
          > = {};

          for (const { key, gm } of batchCheckedMappings) {
            if (gm.packaging_kind === "image_comment") continue;
            const cfg = batchModeConfigs[key] || getInitialBatchModeConfig(gm);
            const unitPrice = Number(gm.goods_price);
            if (gm.requires_comments) {
              const stats = computeBatchModePickStats(gm, cfg);
              const previewEntries = batchPkgMaterials
                .map((m) => cfg.previews?.[m.photo_id])
                .filter((p): p is CommentPickPreviewResponse => Boolean(p));
              let previewErr: string | null = null;
              for (const m of batchPkgMaterials) {
                const p = cfg.previews?.[m.photo_id];
                if (p) {
                  const err = validateModeOrderCount(gm, p.items.length);
                  if (err) {
                    previewErr = `素材 ${m.photo_id} ${err}`;
                    break;
                  }
                }
              }
              const mergedErr = stats.error || previewErr;
              const avgQty =
                previewEntries.length > 0
                  ? previewEntries.reduce((s, p) => s + p.items.length, 0) / previewEntries.length
                  : stats.pickableTotal;
              const costPerMat = !Number.isNaN(unitPrice) ? unitPrice * avgQty : 0;
              perMaterialCost += costPerMat;
              if (mergedErr) hasBatchModeError = true;
              batchValidations[key] = {
                error: mergedErr,
                qty: stats.pickableTotal,
                costPerMaterial: costPerMat,
                shortages: stats.shortages,
              };
            } else {
              const qty = parsePositiveInt(cfg.orderNum);
              const err = validateModeOrderCount(gm, cfg.orderNum);
              const costPerMat = !Number.isNaN(unitPrice) ? unitPrice * qty : 0;
              perMaterialCost += costPerMat;
              if (err) hasBatchModeError = true;
              batchValidations[key] = {
                error: err,
                qty,
                costPerMaterial: costPerMat,
              };
            }
          }

          const totalBatchOrders = hasBatchImageComment
            ? 0
            : batchPkgMaterials.length *
              batchCheckedMappings.filter(({ gm }) => gm.packaging_kind !== "image_comment").length;
          const totalBatchEstimatedCost = perMaterialCost * batchPkgMaterials.length;

          const canSubmitBatch =
            batchSelectedModeKeys.length > 0 &&
            !hasBatchImageComment &&
            batchPkgMaterials.length > 0 &&
            missingShortCount === 0 &&
            !hasBatchModeError &&
            batchCheckedMappings.length > 0 &&
            !batchSubmitting;

          return (
            <div className="space-y-4">
              {missingShortCount > 0 && (
                <div className="flex items-center justify-between gap-3 p-3.5 rounded-xl border border-amber-500/40 bg-amber-500/10 text-xs text-[var(--tone-amber-text)]">
                  <div className="flex items-start gap-2">
                    <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                    <div>
                      <div className="font-semibold">
                        有 {missingShortCount} 条素材尚未获取快手短链，无法参与批量下单
                      </div>
                      <div className="opacity-85 mt-0.5">
                        请先剔除无短链素材，或关闭弹窗后使用「批量刷新短链」补齐
                      </div>
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() =>
                      setBatchPkgMaterials((prev) => prev.filter((m) => Boolean(m.short_url)))
                    }
                    className="px-3 py-1.5 rounded-lg bg-amber-500 text-white font-semibold hover:brightness-105 shrink-0 cursor-pointer"
                  >
                    剔除无短链素材
                  </button>
                </div>
              )}

              {/* Selected materials list */}
              <div className="max-h-36 overflow-y-auto rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] divide-y divide-[var(--border-subtle)]">
                {batchPkgMaterials.length === 0 ? (
                  <div className="py-6 text-center text-xs text-[var(--text-muted)]">
                    暂无待下单素材
                  </div>
                ) : (
                  batchPkgMaterials.map((m) => (
                    <div
                      key={m.photo_id}
                      className="flex items-center justify-between gap-3 px-3 py-2 text-xs"
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="font-mono text-[var(--accent-1)] shrink-0">
                          {m.photo_id}
                        </span>
                        <span className="text-[var(--text-main)] truncate">
                          {m.photo_name || "未命名素材"}
                        </span>
                        {m.brand_name && (
                          <span className="text-[10px] px-1.5 py-0.5 rounded-full border badge-violet font-medium shrink-0">
                            {m.brand_name}
                          </span>
                        )}
                      </div>
                      {m.short_url ? (
                        <span className="text-[11px] text-[var(--tone-emerald-text)] shrink-0">
                          短链就绪
                        </span>
                      ) : (
                        <span className="text-[11px] text-[var(--tone-amber-text)] shrink-0">
                          缺少短链
                        </span>
                      )}
                    </div>
                  ))
                )}
              </div>

              {/* Multi-mode selection (no pre-selection) */}
              <div className="space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <label className="text-xs font-semibold text-[var(--text-muted)]">
                    选择包装方式（无默认选中，可多选组合）
                  </label>
                  <span className="text-xs text-[var(--text-muted)]">
                    已选 {batchSelectedModeKeys.length} 种
                  </span>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                  {goodsMappings.map((gm) => {
                    const key = `goods:${gm.goods_id}`;
                    const checked = batchSelectedModeKeys.includes(key);
                    const kindLabel = getPackagingKindLabel(gm.packaging_kind);
                    const isReservedKind = gm.packaging_kind === "image_comment";
                    return (
                      <label
                        key={`batch-${key}`}
                        className={`flex items-start gap-2.5 p-3 rounded-xl border transition-all cursor-pointer ${
                          checked
                            ? "border-[var(--accent-1)] bg-[var(--accent-1)]/5"
                            : "border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)]"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleBatchMode(key, gm)}
                          className="w-4 h-4 mt-0.5 rounded accent-[var(--accent-1)] shrink-0 cursor-pointer"
                        />
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex items-center gap-1.5 flex-wrap">
                            <span className="text-sm font-semibold text-[var(--text-main)] truncate">
                              {gm.display_name || gm.goods_name}
                            </span>
                            <span
                              className={`text-[10px] px-1.5 py-0.5 rounded-full border font-medium ${
                                isReservedKind ? "badge-crimson" : "badge-sky"
                              }`}
                            >
                              {kindLabel}
                            </span>
                            <span
                              className={`text-[10px] px-1.5 py-0.5 rounded-full border ${
                                gm.requires_comments ? "badge-amber" : "badge-emerald"
                              }`}
                            >
                              {gm.requires_comments ? "需要评论" : "仅需数量"}
                            </span>
                          </div>
                          <div className="text-[11px] text-[var(--text-muted)] flex items-center gap-2 flex-wrap">
                            <span>单价 ¥{gm.goods_price}</span>
                            <span>
                              范围 {gm.goods_min_num}~{gm.goods_max_num}
                            </span>
                            {gm.goods_beishu && gm.goods_beishu > 1 && (
                              <span>{gm.goods_beishu}的倍数</span>
                            )}
                          </div>
                        </div>
                      </label>
                    );
                  })}

                  {!hasConfiguredImageComment && (
                    <label
                      className={`flex items-start gap-2.5 p-3 rounded-xl border transition-all cursor-pointer ${
                        batchSelectedModeKeys.includes(RESERVED_IMAGE_MODE_KEY)
                          ? "border-amber-500 bg-amber-500/10"
                          : "border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)]"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={batchSelectedModeKeys.includes(RESERVED_IMAGE_MODE_KEY)}
                        onChange={() => toggleBatchMode(RESERVED_IMAGE_MODE_KEY)}
                        className="w-4 h-4 mt-0.5 rounded accent-[var(--accent-1)] shrink-0 cursor-pointer"
                      />
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span className="text-sm font-semibold text-[var(--text-main)]">
                            快手评论（开发中...）
                          </span>
                          <span className="text-[10px] px-1.5 py-0.5 rounded-full border badge-crimson">
                            图评
                          </span>
                          <span className="text-[10px] px-1.5 py-0.5 rounded-full border badge-amber">
                            需要评论
                          </span>
                        </div>
                        <div className="text-[11px] text-[var(--text-muted)]">
                          图评通道开发中，暂未启用下单
                        </div>
                      </div>
                    </label>
                  )}
                </div>
              </div>

              {hasBatchImageComment && (
                <div className="flex items-center gap-2.5 p-3.5 rounded-xl border border-amber-500/40 bg-amber-500/10 text-xs text-[var(--tone-amber-text)]">
                  <AlertTriangle className="w-4 h-4 shrink-0" />
                  <span>{IMAGE_COMMENT_RESERVED_MSG}</span>
                </div>
              )}

              {/* Per-mode batch panels */}
              {batchSelectedModeKeys.length === 0 ? (
                <div className="rounded-xl border border-dashed border-[var(--border-subtle)] py-7 text-center text-xs text-[var(--text-muted)]">
                  请先勾选至少一种包装方式以配置下单参数
                </div>
              ) : (
                <div className="space-y-3.5">
                  {batchCheckedMappings
                    .filter(({ gm }) => gm.packaging_kind !== "image_comment")
                    .map(({ key, gm }) => {
                      const cfg = batchModeConfigs[key] || getInitialBatchModeConfig(gm);
                      const valInfo = batchValidations[key];
                      const kindLabel = getPackagingKindLabel(gm.packaging_kind);

                      if (!gm.requires_comments) {
                        return (
                          <div
                            key={`batch-panel-${key}`}
                            className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-4 space-y-3"
                          >
                            <div className="flex items-center justify-between gap-2 flex-wrap">
                              <div className="flex items-center gap-2 flex-wrap">
                                <span className="text-sm font-bold text-[var(--text-main)]">
                                  {gm.display_name || gm.goods_name}
                                </span>
                                <span className="text-[11px] px-2 py-0.5 rounded-full border badge-sky">
                                  {kindLabel}
                                </span>
                                <span className="text-[11px] px-2 py-0.5 rounded-full border badge-emerald">
                                  仅需数量
                                </span>
                              </div>
                              <span className="text-xs text-[var(--text-muted)]">
                                每条素材 ¥{valInfo.costPerMaterial.toFixed(2)}
                              </span>
                            </div>

                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 items-center">
                              <div>
                                <label className="block text-xs text-[var(--text-muted)] mb-1">
                                  每条素材下单数量（{gm.goods_min_num}~{gm.goods_max_num}
                                  {gm.goods_beishu && gm.goods_beishu > 1
                                    ? ` · ${gm.goods_beishu}的倍数`
                                    : ""}
                                  ）
                                </label>
                                <div className="flex items-center gap-1.5">
                                  <button
                                    type="button"
                                    onClick={() =>
                                      updateBatchModeOrderNum(
                                        key,
                                        Math.max(1, parsePositiveInt(cfg.orderNum) - (gm.goods_beishu || 1))
                                      )
                                    }
                                    className="w-9 h-9 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] text-sm font-bold text-[var(--text-main)] hover:bg-[var(--surface-hover)] cursor-pointer shrink-0"
                                  >
                                    -
                                  </button>
                                  <input
                                    type="number"
                                    min={1}
                                    max={gm.goods_max_num || 1000000}
                                    value={cfg.orderNum}
                                    onChange={(e) =>
                                      updateBatchModeOrderNum(key, parseEditableCountInput(e.target.value))
                                    }
                                    className="w-full px-3 py-2 text-center rounded-xl theme-input text-sm font-semibold"
                                  />
                                  <button
                                    type="button"
                                    onClick={() =>
                                      updateBatchModeOrderNum(
                                        key,
                                        parsePositiveInt(cfg.orderNum) + (gm.goods_beishu || 1)
                                      )
                                    }
                                    className="w-9 h-9 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] text-sm font-bold text-[var(--text-main)] hover:bg-[var(--surface-hover)] cursor-pointer shrink-0"
                                  >
                                    +
                                  </button>
                                </div>
                              </div>
                              {valInfo.error && (
                                <div className="text-xs text-[var(--tone-rose-text)] font-medium sm:text-right">
                                  {valInfo.error}
                                </div>
                              )}
                            </div>
                          </div>
                        );
                      }

                      // Batch requires_comments === true panel
                      const stats = computeBatchModePickStats(gm, cfg);
                      return (
                        <div
                          key={`batch-panel-${key}`}
                          className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-4 space-y-3"
                        >
                          <div className="flex items-center justify-between gap-2 flex-wrap">
                            <div className="flex items-center gap-2 flex-wrap">
                              <span className="text-sm font-bold text-[var(--text-main)]">
                                {gm.display_name || gm.goods_name}
                              </span>
                              <span className="text-[11px] px-2 py-0.5 rounded-full border badge-sky">
                                {kindLabel}
                              </span>
                              <span className="text-[11px] px-2 py-0.5 rounded-full border badge-amber">
                                需要评论
                              </span>
                            </div>
                            <div className="text-xs text-[var(--text-muted)]">
                              预计每条素材实抽{" "}
                              <strong className="text-[var(--text-main)]">
                                {stats.pickableTotal}
                              </strong>{" "}
                              条 · ¥{valInfo.costPerMaterial.toFixed(2)}/素材
                            </div>
                          </div>

                          {batchCompatibleGroupScope.hint && (
                            <div className="text-[11px] text-[var(--text-muted)]">
                              {batchCompatibleGroupScope.hint}
                            </div>
                          )}

                          {batchCompatibleCrudeGroups.length === 0 ? (
                            <div className="rounded-xl border border-dashed border-[var(--border-subtle)] py-4 text-center text-xs text-[var(--text-muted)]">
                              暂无兼容的文评分组
                            </div>
                          ) : (
                            <div className="max-h-44 overflow-y-auto rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] divide-y divide-[var(--border-subtle)]">
                              {batchCompatibleCrudeGroups.map((g) => {
                                const isChecked = g.id in cfg.allocations;
                                const reqCnt = cfg.allocations[g.id] ?? "";
                                const activeAvail = g.active_item_count ?? g.item_count ?? 0;
                                const scopeLabel =
                                  g.spu_name ||
                                  (g.brand_id == null ? "全品牌通用" : "品牌通用");
                                return (
                                  <div
                                    key={`batch-${key}-grp-${g.id}`}
                                    className={`flex items-center justify-between gap-3 px-3 py-2 text-xs ${
                                      isChecked ? "bg-[var(--accent-1)]/5" : ""
                                    }`}
                                  >
                                    <label className="flex items-center gap-2.5 min-w-0 flex-1 cursor-pointer">
                                      <input
                                        type="checkbox"
                                        checked={isChecked}
                                        onChange={() => toggleBatchModeGroup(key, gm, g.id)}
                                        className="w-4 h-4 rounded accent-[var(--accent-1)] shrink-0 cursor-pointer"
                                      />
                                      <span className="font-medium text-[var(--text-main)] truncate">
                                        {g.name}
                                      </span>
                                      <span className="text-[10px] px-1.5 py-0.5 rounded border badge-slate shrink-0">
                                        {scopeLabel}
                                      </span>
                                    </label>
                                    <div className="flex items-center gap-2.5 shrink-0">
                                      <span
                                        className={`text-[11px] ${
                                          activeAvail === 0
                                            ? "text-[var(--tone-rose-text)]"
                                            : "text-[var(--text-muted)]"
                                        }`}
                                      >
                                        可用 {activeAvail} 条
                                      </span>
                                      {isChecked && (
                                        <div className="flex items-center gap-1">
                                          <button
                                            type="button"
                                            onClick={() =>
                                              updateBatchModeGroupCount(
                                                key,
                                                gm,
                                                g.id,
                                                Math.max(1, parsePositiveInt(reqCnt) - 1)
                                              )
                                            }
                                            className="w-6 h-6 rounded border border-[var(--border-subtle)] bg-[var(--surface-alt)] text-xs font-bold hover:bg-[var(--surface-hover)] cursor-pointer"
                                          >
                                            -
                                          </button>
                                          <input
                                            type="number"
                                            min={1}
                                            max={200}
                                            value={reqCnt}
                                            onChange={(e) =>
                                              updateBatchModeGroupCount(
                                                key,
                                                gm,
                                                g.id,
                                                parseEditableCountInput(e.target.value)
                                              )
                                            }
                                            className="w-14 px-1.5 py-0.5 text-center rounded border border-[var(--border-subtle)] bg-[var(--input-bg)] text-xs font-semibold text-[var(--text-main)]"
                                          />
                                          <button
                                            type="button"
                                            onClick={() =>
                                              updateBatchModeGroupCount(
                                                key,
                                                gm,
                                                g.id,
                                                Math.min(200, parsePositiveInt(reqCnt) + 1)
                                              )
                                            }
                                            className="w-6 h-6 rounded border border-[var(--border-subtle)] bg-[var(--surface-alt)] text-xs font-bold hover:bg-[var(--surface-hover)] cursor-pointer"
                                          >
                                            +
                                          </button>
                                        </div>
                                      )}
                                    </div>
                                  </div>
                                );
                              })}
                            </div>
                          )}

                          {stats.shortages.length > 0 && (
                            <div className="flex items-start gap-2 p-2.5 rounded-xl border border-amber-500/40 bg-amber-500/10 text-xs text-[var(--tone-amber-text)]">
                              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                              <div className="space-y-0.5">
                                <div className="font-semibold">
                                  部分分组请求数量超过可用条数，下单时将按可用上限抽取：
                                </div>
                                {stats.shortages.map((s) => (
                                  <div key={s.group_id}>
                                    {s.group_name}: 请求 {s.requested} 条，可用 {s.available} 条，实抽{" "}
                                    {s.pickable} 条
                                  </div>
                                ))}
                              </div>
                            </div>
                          )}

                          {valInfo.error && (
                            <div className="text-xs text-[var(--tone-rose-text)] font-medium">
                              {valInfo.error}
                            </div>
                          )}

                          {/* Batch Smart Pick Preview Controls & Per-Material Results */}
                          {(() => {
                            const isBatchPicking = batchPickingModeKey === key;
                            const previewMap = cfg.previews || {};
                            const previewCount = batchPkgMaterials.filter((m) =>
                              Boolean(previewMap[m.photo_id])
                            ).length;
                            const activeMat =
                              batchPkgMaterials.find(
                                (m) => m.photo_id === cfg.activePreviewPhotoId
                              ) || batchPkgMaterials[0];
                            const activePreview = activeMat
                              ? previewMap[activeMat.photo_id]
                              : undefined;
                            const activePreviewErr = activePreview
                              ? validateModeOrderCount(gm, activePreview.items.length)
                              : null;

                            return (
                              <div className="space-y-3 pt-1">
                                <div className="flex items-center justify-between gap-2 flex-wrap">
                                  <div className="flex items-center gap-2 flex-wrap">
                                    <button
                                      type="button"
                                      onClick={() => void runBatchModePickPreview(key, gm, false)}
                                      disabled={
                                        isBatchPicking ||
                                        stats.allocations.length === 0 ||
                                        stats.requestedTotal > 200 ||
                                        batchPkgMaterials.length === 0
                                      }
                                      className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-xs font-semibold disabled:opacity-50 cursor-pointer"
                                    >
                                      <Sparkles className="w-3.5 h-3.5 text-[var(--accent-1)]" />
                                      {isBatchPicking ? "抽评中..." : "智能抽评预览"}
                                    </button>
                                    {previewCount > 0 && (
                                      <button
                                        type="button"
                                        onClick={() => void runBatchModePickPreview(key, gm, true)}
                                        disabled={isBatchPicking}
                                        className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl theme-btn-secondary text-xs font-medium text-[var(--accent-1)] disabled:opacity-50 cursor-pointer"
                                      >
                                        <Shuffle className="w-3.5 h-3.5" />
                                        全部换一批
                                      </button>
                                    )}
                                  </div>
                                  {previewCount > 0 ? (
                                    <span className="text-xs text-[var(--text-muted)]">
                                      已为{" "}
                                      <strong className="text-[var(--text-main)]">
                                        {previewCount}/{batchPkgMaterials.length}
                                      </strong>{" "}
                                      条素材独立随机抽评
                                    </span>
                                  ) : (
                                    <span className="text-[11px] text-[var(--text-muted)]">
                                      未点击预览时，下单也会按所选数量为每条素材独立随机抽评
                                    </span>
                                  )}
                                </div>

                                {previewCount > 0 && (
                                  <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] p-3 space-y-2.5">
                                    {/* Material Selector Pill Strip */}
                                    <div className="flex items-center gap-1.5 overflow-x-auto pb-1">
                                      {batchPkgMaterials.map((m) => {
                                        const mp = previewMap[m.photo_id];
                                        const isActive = activeMat?.photo_id === m.photo_id;
                                        return (
                                          <button
                                            key={`batch-prev-tab-${key}-${m.photo_id}`}
                                            type="button"
                                            onClick={() =>
                                              setBatchModeConfigs((prev) => {
                                                const cur =
                                                  prev[key] || getInitialBatchModeConfig(gm);
                                                return {
                                                  ...prev,
                                                  [key]: {
                                                    ...cur,
                                                    activePreviewPhotoId: m.photo_id,
                                                  },
                                                };
                                              })
                                            }
                                            className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-[11px] border shrink-0 transition-colors cursor-pointer ${
                                              isActive
                                                ? "border-[var(--accent-1)] bg-[var(--accent-1)]/10 text-[var(--accent-1)] font-semibold"
                                                : "border-[var(--border-subtle)] bg-[var(--surface-inset)] text-[var(--text-secondary)] hover:bg-[var(--surface-hover)]"
                                            }`}
                                          >
                                            <span className="max-w-[120px] truncate">
                                              {m.photo_name || m.photo_id}
                                            </span>
                                            {mp && (
                                              <span className="px-1 py-0.5 rounded bg-[var(--surface)] text-[10px] font-mono">
                                                {mp.items.length}条
                                              </span>
                                            )}
                                          </button>
                                        );
                                      })}
                                    </div>

                                    {activeMat && activePreview ? (
                                      <div className="space-y-2">
                                        <div className="flex items-center justify-between gap-2 flex-wrap">
                                          <div className="flex items-center gap-2 text-xs flex-wrap">
                                            <span className="font-mono text-[var(--accent-1)] font-semibold">
                                              {activeMat.photo_id}
                                            </span>
                                            <StatusBadge variant="emerald">
                                              未使用新评 {activePreview.fresh_count} 条
                                            </StatusBadge>
                                            {activePreview.reused_count > 0 && (
                                              <StatusBadge variant="amber">
                                                历史回填 {activePreview.reused_count} 条
                                              </StatusBadge>
                                            )}
                                          </div>
                                          <button
                                            type="button"
                                            onClick={() =>
                                              void rerollSingleBatchMaterialPreview(
                                                key,
                                                gm,
                                                activeMat
                                              )
                                            }
                                            disabled={
                                              batchRerollingPhotoKey ===
                                              `${key}:${activeMat.photo_id}`
                                            }
                                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg theme-btn-secondary text-[11px] text-[var(--accent-1)] disabled:opacity-50 cursor-pointer"
                                          >
                                            <Shuffle className="w-3 h-3" />
                                            {batchRerollingPhotoKey ===
                                            `${key}:${activeMat.photo_id}`
                                              ? "抽评中..."
                                              : "本条换一批"}
                                          </button>
                                        </div>

                                        {activePreview.group_shortages &&
                                          activePreview.group_shortages.length > 0 && (
                                            <div className="text-[11px] text-[var(--tone-amber-text)] bg-amber-500/10 border border-amber-500/30 rounded-lg px-2.5 py-1.5">
                                              部分分组可用评论不足，已按可用上限抽取
                                            </div>
                                          )}

                                        {activePreviewErr && (
                                          <div className="text-[11px] text-[var(--tone-rose-text)] font-medium bg-rose-500/10 border border-rose-500/30 rounded-lg px-2.5 py-1.5">
                                            本素材实抽校验不通过：{activePreviewErr}
                                          </div>
                                        )}

                                        <div className="max-h-48 overflow-y-auto space-y-1.5 pr-0.5">
                                          {activePreview.items.length === 0 ? (
                                            <div className="text-center py-4 text-xs text-[var(--text-muted)]">
                                              该素材暂无可用评论
                                            </div>
                                          ) : (
                                            activePreview.items.map((item, idx) => {
                                              const swapKey = `${key}:${activeMat.photo_id}:${item.id}`;
                                              return (
                                                <div
                                                  key={`batch-item-${activeMat.photo_id}-${item.id}`}
                                                  className="flex items-start justify-between gap-2.5 p-2 rounded-lg bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-xs"
                                                >
                                                  <div className="min-w-0 flex-1 space-y-1">
                                                    <div className="flex items-center gap-1.5 flex-wrap">
                                                      <span className="font-mono text-[11px] text-[var(--text-muted)]">
                                                        #{idx + 1}
                                                      </span>
                                                      {item.group_name && (
                                                        <span className="text-[10px] px-1.5 py-0.5 rounded border badge-slate">
                                                          {item.group_name}
                                                        </span>
                                                      )}
                                                    </div>
                                                    <div className="text-[var(--text-main)] break-words leading-relaxed">
                                                      {item.content}
                                                    </div>
                                                    {item.reply_content && (
                                                      <span className="inline-flex items-center text-[10px] px-1.5 py-0.5 rounded border badge-amber break-all">
                                                        预设回复：{item.reply_content}
                                                      </span>
                                                    )}
                                                  </div>
                                                  <div className="flex items-center gap-1 shrink-0">
                                                    <button
                                                      type="button"
                                                      onClick={() =>
                                                        void handleSwapBatchPreviewItem(
                                                          key,
                                                          gm,
                                                          activeMat,
                                                          item
                                                        )
                                                      }
                                                      disabled={batchSwappingKey === swapKey}
                                                      title={`仅从「${item.group_name || "当前分组"}」内随机换一条`}
                                                      className="px-2 py-1 rounded border border-[var(--border-subtle)] bg-[var(--surface)] text-[11px] text-[var(--text-secondary)] hover:text-[var(--accent-1)] cursor-pointer"
                                                    >
                                                      {batchSwappingKey === swapKey
                                                        ? "替换中..."
                                                        : "换一条"}
                                                    </button>
                                                    <button
                                                      type="button"
                                                      onClick={() =>
                                                        handleRemoveBatchPreviewItem(
                                                          key,
                                                          activeMat.photo_id,
                                                          item.id
                                                        )
                                                      }
                                                      className="px-2 py-1 rounded border border-[var(--border-subtle)] bg-[var(--surface)] text-[11px] text-[var(--text-muted)] hover:text-[var(--tone-rose-text)] cursor-pointer"
                                                    >
                                                      移除
                                                    </button>
                                                  </div>
                                                </div>
                                              );
                                            })
                                          )}
                                        </div>
                                      </div>
                                    ) : (
                                      <div className="text-center py-4 text-xs text-[var(--text-muted)]">
                                        请点击「智能抽评预览」为当前素材抽取评论
                                      </div>
                                    )}
                                  </div>
                                )}
                              </div>
                            );
                          })()}
                        </div>
                      );
                    })}
                </div>
              )}

              {/* Bottom Totals Summary */}
              <div className="flex items-center justify-between gap-3 flex-wrap rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] px-4 py-3 text-xs">
                <div className="flex items-center gap-4 flex-wrap">
                  <span className="text-[var(--text-muted)]">
                    已选方式：
                    <strong className="text-[var(--text-main)] ml-1">
                      {batchSelectedModeKeys.length} 种
                    </strong>
                  </span>
                  <span className="text-[var(--text-muted)]">
                    预计生成订单：
                    <strong className="text-[var(--text-main)] ml-1">
                      {totalBatchOrders} 笔
                    </strong>
                  </span>
                  <span className="text-[var(--text-muted)]">
                    预估总费用：
                    <strong className="text-[var(--accent-1)] ml-1">
                      ¥{totalBatchEstimatedCost.toFixed(2)}
                    </strong>
                  </span>
                </div>
                <span className="text-[var(--text-muted)]">
                  嗨创可用余额：
                  <strong className="text-[var(--text-main)] ml-1">
                    {formatBalance(yunyekaInfo?.userBalance)}
                  </strong>
                </span>
              </div>

              <div className="flex items-center justify-between gap-3 flex-wrap pt-2 border-t border-[var(--border-subtle)]">
                <label className="inline-flex items-center gap-2 text-xs text-[var(--text-secondary)] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={batchAutoReplyEnabled}
                    onChange={(e) => setBatchAutoReplyEnabled(e.target.checked)}
                    className="w-4 h-4 accent-[var(--accent-1)]"
                  />
                  评论订单完成后自动回复预设评论
                </label>
                <div className="flex justify-end gap-2.5">
                  <button
                    type="button"
                    disabled={batchSubmitting}
                    onClick={() => setBatchPkgOpen(false)}
                    className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleSubmitBatchOrder()}
                    disabled={!canSubmitBatch}
                    className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-50 cursor-pointer"
                  >
                    {hasBatchImageComment
                      ? "图评渠道暂未启用"
                      : batchSubmitting
                      ? `批量下单中（共 ${totalBatchOrders} 笔）...`
                      : `确认批量下单 (${totalBatchOrders} 笔)`}
                  </button>
                </div>
              </div>
            </div>
          );
        })()}
      </Modal>

      {/* Image Lightbox Modal */}
      <Modal
        open={Boolean(lightboxImage)}
        onClose={() => setLightboxImage(null)}
        title="评论配图预览"
        maxWidthClass="max-w-3xl"
      >
        {lightboxImage && (
          <div className="space-y-4">
            <div className="flex items-center justify-center rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] p-3 max-h-[65vh] overflow-auto">
              <AuthImage
                filename={lightboxImage}
                alt="评论配图大图"
                className="max-w-full max-h-[60vh] object-contain rounded-lg"
              />
            </div>
            <div className="flex justify-end gap-2.5">
              <button
                type="button"
                onClick={() => setLightboxImage(null)}
                className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
              >
                关闭
              </button>
              <button
                type="button"
                onClick={() => void handleDownloadImage(lightboxImage)}
                disabled={downloadingImage}
                className="inline-flex items-center gap-1.5 px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-50 cursor-pointer"
              >
                <Download className="w-4 h-4" />
                {downloadingImage ? "下载中..." : "下载配图"}
              </button>
            </div>
          </div>
        )}
      </Modal>

      {/* Order Detail Drawer */}
      <OrderDetailDrawer
        material={drawerMaterial}
        onClose={() => setDrawerMaterial(null)}
        onMaterialUpdated={(updated) => {
          if (updated) {
            setDrawerMaterial(updated);
          }
          void loadMaterials();
          void loadActiveOrderCount();
        }}
      />

      {/* Video Player Modal */}
      <VideoPlayerModal
        open={Boolean(videoModalMat)}
        onClose={() => setVideoModalMat(null)}
        photoId={videoModalMat?.photo_id || ""}
        photoName={videoModalMat?.photo_name}
        coverUrl={videoModalMat?.cover_url}
        videoUrl={videoModalMat?.video_url}
        onRequestRefreshMedia={(pid) => void handleRequestRefreshMedia(pid)}
      />

      {/* Creator Tag Recovery Confirmation Modal */}
      <Modal
        open={tagRecoveryModalOpen}
        onClose={() => setTagRecoveryModalOpen(false)}
        title="确认补跑素材打标"
      >
        <div className="space-y-4 text-xs">
          <div className="flex items-center justify-between">
            <label className="inline-flex items-center gap-2 cursor-pointer text-[var(--text-main)]">
              <input
                type="checkbox"
                checked={
                  Boolean(pendingTagRecovery?.items.length) &&
                  selectedRecoveryMatIds.length === pendingTagRecovery?.items.length
                }
                onChange={(e) => {
                  if (!pendingTagRecovery) return;
                  setSelectedRecoveryMatIds(
                    e.target.checked ? pendingTagRecovery.items.map((x) => x.material_id) : []
                  );
                }}
                className="accent-[var(--accent-1)]"
              />
              全选（已选 {selectedRecoveryMatIds.length} / {pendingTagRecovery?.total || 0} 条）
            </label>
            <StatusBadge variant={pendingTagRecovery?.dsp_web_active ? "emerald" : "rose"}>
              {pendingTagRecovery?.dsp_web_active ? "金牛网页已恢复" : "金牛网页未恢复"}
            </StatusBadge>
          </div>

          <div className="max-h-72 overflow-y-auto space-y-2 pr-1">
            {(pendingTagRecovery?.items || []).map((it) => {
              const checked = selectedRecoveryMatIds.includes(it.material_id);
              return (
                <label
                  key={it.material_id}
                  className="flex items-start gap-2.5 p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-alt)] cursor-pointer"
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() =>
                      setSelectedRecoveryMatIds((prev) =>
                        prev.includes(it.material_id)
                          ? prev.filter((id) => id !== it.material_id)
                          : [...prev, it.material_id]
                      )
                    }
                    className="mt-0.5 accent-[var(--accent-1)]"
                  />
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-mono font-semibold text-[var(--text-main)]">
                        {it.photo_id}
                      </span>
                      {it.brand_name && (
                        <StatusBadge variant="violet">{it.brand_name}</StatusBadge>
                      )}
                    </div>
                    {it.photo_name && (
                      <div className="text-[var(--text-secondary)] truncate">{it.photo_name}</div>
                    )}
                    {it.rename_error && (
                      <div className="text-[11px] text-rose-400 truncate">{it.rename_error}</div>
                    )}
                  </div>
                </label>
              );
            })}
          </div>

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              disabled={tagRecoverySubmitting || selectedRecoveryMatIds.length === 0}
              onClick={() => void handleConfirmTagRecovery(true)}
              className="px-3.5 py-2 rounded-xl theme-btn-secondary cursor-pointer disabled:opacity-50"
            >
              忽略所选
            </button>
            <button
              type="button"
              disabled={
                tagRecoverySubmitting ||
                selectedRecoveryMatIds.length === 0 ||
                !pendingTagRecovery?.dsp_web_active
              }
              onClick={() => void handleConfirmTagRecovery(false)}
              className="px-4 py-2 rounded-xl theme-btn-primary font-semibold cursor-pointer disabled:opacity-50"
            >
              {tagRecoverySubmitting ? "补跑中..." : "确认补打标"}
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
