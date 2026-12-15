import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  AlertTriangle,
  CheckCircle2,
  Film,
  Layers,
  ListChecks,
  RefreshCw,
  Search,
  Settings,
  ShieldAlert,
  Trash2,
  XCircle,
} from "lucide-react";
import { GlassCard } from "@/components/GlassCard";
import { Modal } from "@/components/Modal";
import { PermissionGate } from "@/components/PermissionGate";
import { StatusBadge, VisibilityStatusBadge } from "@/components/StatusBadge";
import { useToast } from "@/components/Toast";
import { TruncatedText } from "@/components/TruncatedText";
import { api, unwrapList } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDateTime } from "@/lib/format";
import { PERMS } from "@/lib/permissions";
import type {
  BrandTreeItem,
  ConfirmDeleteRecoveryResponse,
  CreatorAccount,
  PendingDeleteRecoveryResponse,
  VisibilityBatchDeleteResponse,
  VisibilityDeletePreviewResponse,
  VisibilityEspVideoItem,
  VisibilityEspVideoListResponse,
  VisibilityLogRecord,
} from "@/types/api";

const MAX_BATCH_DELETE = 50;

function formatEpochMs(ms?: number | null): string {
  if (!ms) return "—";
  try {
    return new Date(ms).toLocaleString("zh-CN", { hour12: false });
  } catch {
    return "—";
  }
}

function renderActionBadge(action: string) {
  if (action === "sync_and_delete") {
    return <StatusBadge variant="sky">同步主页并删除</StatusBadge>;
  }
  if (action === "delete_only") {
    return <StatusBadge variant="rose">主页直接删除</StatusBadge>;
  }
  return <StatusBadge variant="slate">删除</StatusBadge>;
}

export function CreatorVisibilityPage() {
  const { showToast } = useToast();
  const navigate = useNavigate();
  const { user, can } = useAuth();
  const isSuperAdmin = Boolean(user?.roles?.includes("super_admin"));
  const canRecoverDelete = can(PERMS.VISIBILITY_RECOVER_DELETE);

  const [brands, setBrands] = useState<BrandTreeItem[]>([]);
  const [brandFilterId, setBrandFilterId] = useState<number | null>(null);
  const [accounts, setAccounts] = useState<CreatorAccount[]>([]);
  const [accountsLoading, setAccountsLoading] = useState(true);

  // Workbench state
  const [selectedAccountId, setSelectedAccountId] = useState<string>("");
  const [pickerTab, setPickerTab] = useState<"esp" | "manual">("esp");
  const [photoIdsText, setPhotoIdsText] = useState("");

  // ESP Video Library state
  const [espSourceFilter, setEspSourceFilter] = useState<"" | "0" | "10">("");
  const [espDays, setEspDays] = useState<number>(30);
  const [espQueryInput, setEspQueryInput] = useState("");
  const [espQuery, setEspQuery] = useState("");
  const [espPage, setEspPage] = useState(1);
  const [espVideos, setEspVideos] = useState<VisibilityEspVideoItem[]>([]);
  const [espTotal, setEspTotal] = useState(0);
  const [espLoading, setEspLoading] = useState(false);
  const [espError, setEspError] = useState<string | null>(null);
  const [selectedEspIds, setSelectedEspIds] = useState<string[]>([]);

  // Preview & Delete Confirmation Modal
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [previewData, setPreviewData] = useState<VisibilityDeletePreviewResponse | null>(null);
  const [confirmCountInput, setConfirmCountInput] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [deleteResult, setDeleteResult] = useState<VisibilityBatchDeleteResponse | null>(null);

  // Logs state
  const [logs, setLogs] = useState<VisibilityLogRecord[]>([]);
  const [logsTotal, setLogsTotal] = useState(0);
  const [logsPage, setLogsPage] = useState(1);
  const [logsAccountFilter, setLogsAccountFilter] = useState("");
  const [logsStatusFilter, setLogsStatusFilter] = useState("");
  const [logsPhotoSearch, setLogsPhotoSearch] = useState("");

  // Creator-confirmed delete recovery
  const [pendingDeleteRecovery, setPendingDeleteRecovery] =
    useState<PendingDeleteRecoveryResponse | null>(null);
  const [deleteRecoveryModalOpen, setDeleteRecoveryModalOpen] = useState(false);
  const [selectedRecoveryLogIds, setSelectedRecoveryLogIds] = useState<number[]>([]);
  const [deleteRecoverySubmitting, setDeleteRecoverySubmitting] = useState(false);

  const brandMap = useMemo(() => new Map(brands.map((b) => [b.id, b])), [brands]);
  const initializedSingleBrandRef = useRef(false);

  const selectedAccount = useMemo(
    () => accounts.find((a) => String(a.id) === selectedAccountId) ?? null,
    [accounts, selectedAccountId]
  );

  useEffect(() => {
    let active = true;
    api
      .get<BrandTreeItem[] | { items: BrandTreeItem[]; total?: number }>("/api/v1/brands/tree")
      .then((brandRes) => {
        if (!active) return;
        const brandList = Array.isArray(brandRes) ? brandRes : unwrapList(brandRes).items;
        setBrands(brandList);
        if (!initializedSingleBrandRef.current && !isSuperAdmin && brandList.length === 1) {
          initializedSingleBrandRef.current = true;
          setBrandFilterId(brandList[0].id);
        }
      })
      .catch(() => {
        if (active) setBrands([]);
      });
    return () => {
      active = false;
    };
  }, [isSuperAdmin]);

  const loadAccounts = useCallback(async () => {
    setAccountsLoading(true);
    try {
      const brandParam = brandFilterId !== null ? { brand_id: brandFilterId } : undefined;
      const accRes = await api.get<CreatorAccount[] | { items: CreatorAccount[]; total: number }>(
        "/api/v1/visibility/accounts",
        brandParam
      );
      const accList = unwrapList(accRes).items;
      setAccounts(accList);
      setSelectedAccountId((prev) => {
        if (accList.length === 0) return "";
        if (prev && accList.some((a) => String(a.id) === prev)) return prev;
        return String(accList[0].id);
      });
    } catch (err) {
      showToast(err instanceof Error ? err.message : "加载创作者账号失败", "error");
    } finally {
      setAccountsLoading(false);
    }
  }, [brandFilterId, showToast]);

  const loadLogs = useCallback(async () => {
    try {
      const params: Record<string, string | number> = {
        page: logsPage,
        page_size: 20,
      };
      if (brandFilterId !== null) params.brand_id = brandFilterId;
      if (logsAccountFilter) params.creator_account_id = Number(logsAccountFilter);
      if (logsStatusFilter) params.result_status = logsStatusFilter;
      if (logsPhotoSearch.trim()) params.photo_id = logsPhotoSearch.trim();
      const res = await api.get<VisibilityLogRecord[] | { items: VisibilityLogRecord[]; total: number }>(
        "/api/v1/visibility/logs",
        params
      );
      const parsed = unwrapList(res);
      setLogs(parsed.items);
      setLogsTotal(parsed.total);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "加载操作记录失败", "error");
    }
  }, [brandFilterId, logsAccountFilter, logsPage, logsPhotoSearch, logsStatusFilter, showToast]);

  useEffect(() => {
    void loadAccounts();
  }, [loadAccounts]);

  useEffect(() => {
    void loadLogs();
  }, [loadLogs]);

  const loadPendingDeleteRecovery = useCallback(async () => {
    if (!canRecoverDelete) return;
    try {
      const res = await api.get<PendingDeleteRecoveryResponse>(
        "/api/v1/visibility/pending-delete-recovery"
      );
      setPendingDeleteRecovery(res);
      setSelectedRecoveryLogIds(res.items.map((x) => x.log_id));
    } catch {
      // ignore
    }
  }, [canRecoverDelete]);

  useEffect(() => {
    void loadPendingDeleteRecovery();
  }, [loadPendingDeleteRecovery]);

  const handleConfirmDeleteRecovery = async (dismiss: boolean) => {
    if (selectedRecoveryLogIds.length === 0) {
      showToast("请先选择至少一条记录", "warning");
      return;
    }
    setDeleteRecoverySubmitting(true);
    try {
      const res = await api.post<ConfirmDeleteRecoveryResponse>(
        "/api/v1/visibility/confirm-delete-recovery",
        { log_ids: selectedRecoveryLogIds, dismiss }
      );
      if (dismiss) {
        showToast(`已忽略 ${res.success_count} 条待补删记录`, "info");
      } else {
        showToast(
          `补删完成：成功 ${res.success_count} 条，失败 ${res.failed_count} 条`,
          res.failed_count > 0 ? "warning" : "success"
        );
      }
      setDeleteRecoveryModalOpen(false);
      await Promise.all([loadPendingDeleteRecovery(), loadLogs()]);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "补跑删除失败", "error");
    } finally {
      setDeleteRecoverySubmitting(false);
    }
  };

  const loadEspVideos = useCallback(async () => {
    if (!selectedAccountId) {
      setEspVideos([]);
      setEspTotal(0);
      setEspError(null);
      return;
    }
    const acc = accounts.find((a) => String(a.id) === selectedAccountId);
    if (!acc) return;
    if (!acc.oauth_account_id && !acc.advertiser_id) {
      setEspVideos([]);
      setEspTotal(0);
      setEspError("当前创作者账号尚未关联磁力金牛账户，请前往「系统与配置 → 快手创作者账号」关联后再挑选视频");
      return;
    }

    setEspLoading(true);
    setEspError(null);
    try {
      const params: Record<string, string | number> = {
        creator_account_id: acc.id,
        days: espDays,
        page_num: espPage,
        page_size: 20,
      };
      if (espSourceFilter) params.photo_source = espSourceFilter;
      if (espQuery.trim()) params.query_value = espQuery.trim();
      const res = await api.get<VisibilityEspVideoListResponse>(
        "/api/v1/visibility/esp-videos",
        params
      );
      setEspVideos(res.items || []);
      setEspTotal(res.total || 0);
    } catch (err) {
      setEspVideos([]);
      setEspTotal(0);
      setEspError(err instanceof Error ? err.message : "拉取磁力金牛视频库失败");
    } finally {
      setEspLoading(false);
    }
  }, [accounts, espDays, espPage, espQuery, espSourceFilter, selectedAccountId]);

  useEffect(() => {
    if (pickerTab === "esp") {
      void loadEspVideos();
    }
  }, [loadEspVideos, pickerTab]);

  useEffect(() => {
    setSelectedEspIds([]);
    setEspPage(1);
  }, [selectedAccountId]);

  const manualParsedIds = useMemo(
    () =>
      Array.from(
        new Set(
          photoIdsText
            .split(/[\s,;\n\r]+/)
            .map((s) => s.trim())
            .filter(Boolean)
        )
      ),
    [photoIdsText]
  );

  const activeTargetIds = pickerTab === "esp" ? selectedEspIds : manualParsedIds;

  const toggleSelectEsp = (pid: string) => {
    setSelectedEspIds((prev) => {
      if (prev.includes(pid)) return prev.filter((x) => x !== pid);
      if (prev.length >= MAX_BATCH_DELETE) {
        showToast(`单批最多选择 ${MAX_BATCH_DELETE} 条视频`, "warning");
        return prev;
      }
      return [...prev, pid];
    });
  };

  const selectableCurrentPageIds = useMemo(
    () =>
      espVideos
        .filter((v) => v.photo_status !== 14 && v.visibility_status !== "deleted")
        .map((v) => v.photo_id),
    [espVideos]
  );

  const allCurrentPageSelected =
    selectableCurrentPageIds.length > 0 &&
    selectableCurrentPageIds.every((id) => selectedEspIds.includes(id));

  const toggleSelectAllCurrentPage = () => {
    if (allCurrentPageSelected) {
      setSelectedEspIds((prev) => prev.filter((id) => !selectableCurrentPageIds.includes(id)));
      return;
    }
    setSelectedEspIds((prev) => {
      const merged = [...prev];
      for (const id of selectableCurrentPageIds) {
        if (!merged.includes(id)) {
          if (merged.length >= MAX_BATCH_DELETE) {
            showToast(`单批最多选择 ${MAX_BATCH_DELETE} 条视频，已截断`, "warning");
            break;
          }
          merged.push(id);
        }
      }
      return merged;
    });
  };

  const handleOpenDeletePreview = async () => {
    if (!selectedAccountId) {
      showToast("请先在「系统与配置」绑定并选择一个创作者账号", "warning");
      return;
    }
    if (activeTargetIds.length === 0) {
      showToast("请至少选择或输入 1 条视频素材 ID", "warning");
      return;
    }
    if (activeTargetIds.length > MAX_BATCH_DELETE) {
      showToast(`单批最多支持 ${MAX_BATCH_DELETE} 条视频删除操作`, "warning");
      return;
    }

    setPreviewLoading(true);
    setDeleteResult(null);
    setConfirmCountInput("");
    try {
      const res = await api.post<VisibilityDeletePreviewResponse>("/api/v1/visibility/preview", {
        creator_account_id: Number(selectedAccountId),
        photo_ids: activeTargetIds,
      });
      setPreviewData(res);
      setPreviewOpen(true);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "预检失败", "error");
    } finally {
      setPreviewLoading(false);
    }
  };

  const handleConfirmBatchDelete = async () => {
    if (!previewData) return;
    if (previewData.executable_count <= 0) {
      showToast("当前没有可执行的删除条目", "warning");
      return;
    }
    if (Number(confirmCountInput.trim()) !== previewData.executable_count) {
      showToast(`请输入 ${previewData.executable_count} 以确认永久删除`, "warning");
      return;
    }

    setDeleting(true);
    try {
      const res = await api.post<VisibilityBatchDeleteResponse>("/api/v1/visibility/batch-delete", {
        creator_account_id: previewData.creator_account_id,
        photo_ids: previewData.items.map((it) => it.photo_id),
        confirm_count: Number(confirmCountInput.trim()),
      });
      setDeleteResult(res);
      if (res.failed_count > 0) {
        showToast(
          `删除完成：成功 ${res.success_count} 条，跳过 ${res.skipped_count} 条，失败 ${res.failed_count} 条`,
          res.success_count > 0 ? "warning" : "error"
        );
      } else {
        showToast(
          `批量删除成功：共删除 ${res.success_count} 条（已同步更新素材台账）`,
          "success"
        );
      }
      if (pickerTab === "esp") {
        setSelectedEspIds([]);
        void loadEspVideos();
      } else {
        setPhotoIdsText("");
      }
      void loadLogs();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "批量删除失败", "error");
    } finally {
      setDeleting(false);
    }
  };

  const showAllBrandsPill = isSuperAdmin || brands.length > 1;
  const espTotalPages = Math.max(1, Math.ceil(espTotal / 20));
  const logsTotalPages = Math.max(1, Math.ceil(logsTotal / 20));

  return (
    <div className="space-y-6">
      {/* Header */}
      <div
        data-tour="visibility-header"
        className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4"
      >
        <div>
          <h1 className="text-2xl font-extrabold text-[var(--text-main)]">视频可见性管理</h1>
        </div>
        <PermissionGate perm={PERMS.SYS_CREATOR_READ}>
          <button
            type="button"
            onClick={() => navigate("/admin/settings")}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer shrink-0"
          >
            <Settings className="w-4 h-4 text-[var(--accent-3)]" />
            前往系统与配置管理账号
          </button>
        </PermissionGate>
      </div>

      {/* Brand Filter Bar */}
      {brands.length > 0 && (
        <div className="glass-panel rounded-2xl px-4 py-3 border border-[var(--border-subtle)] flex items-center gap-2 flex-wrap">
          <span className="text-xs font-semibold text-[var(--text-muted)] shrink-0 mr-1">
            品牌：
          </span>
          {showAllBrandsPill && (
            <button
              type="button"
              onClick={() => {
                setBrandFilterId(null);
                setLogsPage(1);
              }}
              className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-medium border transition-all cursor-pointer ${
                brandFilterId === null
                  ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] border-transparent shadow-sm"
                  : "bg-[var(--surface)] text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]"
              }`}
            >
              全部
            </button>
          )}
          {brands.map((brand) => {
            const active = brandFilterId === brand.id;
            const monogram = (brand.logo_text || brand.name.slice(0, 1) || "品").slice(0, 2);
            const badgeColor = brand.accent_color || "var(--accent-1)";
            return (
              <button
                key={brand.id}
                type="button"
                onClick={() => {
                  setBrandFilterId(brand.id);
                  setLogsPage(1);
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
      )}

      <PermissionGate perm={PERMS.VISIBILITY_RECOVER_DELETE}>
        {pendingDeleteRecovery && pendingDeleteRecovery.total > 0 && (
          <div className="glass-panel rounded-2xl px-4 py-3 border border-amber-500/35 bg-amber-500/10 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
            <div className="flex items-center gap-2 text-[var(--text-main)]">
              <AlertTriangle className="w-4 h-4 text-[var(--tone-amber-text)] shrink-0" />
              <span>
                你有 <strong className="text-[var(--tone-amber-text)]">{pendingDeleteRecovery.total}</strong> 条视频删除任务因登录过期失败
              </span>
            </div>
            <button
              type="button"
              onClick={() => setDeleteRecoveryModalOpen(true)}
              className="px-3 py-1.5 rounded-xl theme-btn-primary text-xs font-semibold shrink-0 cursor-pointer"
            >
              查看并确认补跑
            </button>
          </div>
        )}
      </PermissionGate>

      {/* Full-width Batch Delete Workbench */}
      <GlassCard data-tour="visibility-workbench" className="p-5 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <h2 className="text-base font-bold text-[var(--text-main)] flex items-center gap-2">
            <ShieldAlert className="w-4 h-4 text-[var(--tone-rose-text)]" />
            同步主页并批量删除工作台
          </h2>
          <div className="inline-flex rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-0.5">
            <button
              type="button"
              onClick={() => setPickerTab("esp")}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors cursor-pointer ${
                pickerTab === "esp"
                  ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] shadow-sm"
                  : "text-[var(--text-secondary)] hover:text-[var(--text-main)]"
              }`}
            >
              <Film className="w-3.5 h-3.5" />
              从磁力金牛视频库挑选
            </button>
            <button
              type="button"
              onClick={() => setPickerTab("manual")}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors cursor-pointer ${
                pickerTab === "manual"
                  ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] shadow-sm"
                  : "text-[var(--text-secondary)] hover:text-[var(--text-main)]"
              }`}
            >
              <ListChecks className="w-3.5 h-3.5" />
              手动粘贴素材 ID
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-12 gap-3 items-end">
          <div className="lg:col-span-6">
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              当前执行创作者账号
            </label>
            <div className="flex items-center gap-2">
              <select
                value={selectedAccountId}
                onChange={(e) => setSelectedAccountId(e.target.value)}
                disabled={accountsLoading}
                className="flex-1 px-3 py-2 rounded-xl theme-select text-sm"
              >
                {accounts.length === 0 ? (
                  <option value="">
                    {accountsLoading ? "加载账号中..." : "尚未配置创作者账号，请前往「系统与配置」添加"}
                  </option>
                ) : (
                  accounts.map((a) => {
                    const bName =
                      a.brand_name || (a.brand_id ? brandMap.get(a.brand_id)?.name : null);
                    return (
                      <option key={a.id} value={a.id}>
                        {bName ? `[${bName}] ` : ""}
                        {a.label} ({a.nickname || a.kuaishou_uid || a.status})
                        {a.oauth_account_name ? ` · 金牛:${a.oauth_account_name}` : ""}
                      </option>
                    );
                  })
                )}
              </select>
              <button
                type="button"
                onClick={() => void loadAccounts()}
                className="p-2 rounded-xl theme-btn-secondary cursor-pointer"
                title="刷新账号列表"
              >
                <RefreshCw className={`w-4 h-4 ${accountsLoading ? "animate-spin" : ""}`} />
              </button>
            </div>
          </div>
          <div className="lg:col-span-6 text-xs text-[var(--text-muted)] bg-[var(--surface-inset)] border border-[var(--border-subtle)] rounded-xl px-3.5 py-2.5 flex items-center justify-between gap-2">
            <div>
              删除规则：<span className="text-[var(--tone-sky-text)] font-medium">本地上传</span> 先同步主页再删除；
              <span className="text-[var(--tone-rose-text)] font-medium"> 个人主页</span> 直接删除
            </div>
            {selectedAccount && (
              <StatusBadge
                variant={
                  selectedAccount.status === "active"
                    ? "emerald"
                    : selectedAccount.status === "expired"
                    ? "rose"
                    : "slate"
                }
              >
                {selectedAccount.status === "active"
                  ? "登录态有效"
                  : selectedAccount.status === "expired"
                  ? "登录态失效"
                  : "未检测"}
              </StatusBadge>
            )}
          </div>
        </div>

        {pickerTab === "esp" ? (
          <div className="space-y-3">
            {/* Filters */}
            <div className="flex flex-wrap items-center gap-2">
              <div className="inline-flex rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-0.5">
                {[
                  { value: "" as const, label: "全部来源" },
                  { value: "0" as const, label: "本地上传" },
                  { value: "10" as const, label: "个人主页" },
                ].map((opt) => (
                  <button
                    key={opt.value || "all"}
                    type="button"
                    onClick={() => {
                      setEspSourceFilter(opt.value);
                      setEspPage(1);
                    }}
                    className={`px-2.5 py-1 rounded-lg text-xs font-medium cursor-pointer ${
                      espSourceFilter === opt.value
                        ? "bg-[var(--surface-hover)] text-[var(--text-main)] border border-[var(--border-strong)]"
                        : "text-[var(--text-muted)] hover:text-[var(--text-main)]"
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              <select
                value={espDays}
                onChange={(e) => {
                  setEspDays(Number(e.target.value));
                  setEspPage(1);
                }}
                className="px-2.5 py-1.5 rounded-xl theme-select text-xs"
              >
                <option value={7}>近 7 天</option>
                <option value={30}>近 30 天</option>
                <option value={90}>近 90 天</option>
              </select>

              <div className="flex-1 min-w-[200px] flex items-center gap-1.5">
                <div className="relative flex-1">
                  <Search className="w-3.5 h-3.5 text-[var(--text-muted)] absolute left-2.5 top-1/2 -translate-y-1/2" />
                  <input
                    type="text"
                    value={espQueryInput}
                    onChange={(e) => setEspQueryInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        setEspQuery(espQueryInput.trim());
                        setEspPage(1);
                      }
                    }}
                    placeholder="搜素材名称或输入素材ID..."
                    className="w-full pl-8 pr-3 py-1.5 rounded-xl theme-input text-xs"
                  />
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setEspQuery(espQueryInput.trim());
                    setEspPage(1);
                  }}
                  className="px-3 py-1.5 rounded-xl theme-btn-secondary text-xs cursor-pointer"
                >
                  查询
                </button>
                <button
                  type="button"
                  onClick={() => void loadEspVideos()}
                  disabled={espLoading}
                  className="p-1.5 rounded-xl theme-btn-secondary cursor-pointer"
                  title="刷新视频库"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${espLoading ? "animate-spin" : ""}`} />
                </button>
              </div>
            </div>

            {/* ESP Video Table */}
            {accounts.length === 0 && !accountsLoading ? (
              <div className="rounded-xl border border-dashed border-[var(--border-strong)] bg-[var(--surface-inset)] p-8 text-center space-y-2">
                <div className="text-xs text-[var(--text-muted)]">
                  尚未绑定快手创作者账号，请先前往「系统与配置 → 快手创作者账号」扫码或粘贴 Cookie 添加
                </div>
                <PermissionGate perm={PERMS.SYS_CREATOR_READ}>
                  <button
                    type="button"
                    onClick={() => navigate("/admin/settings")}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg theme-btn-secondary text-xs cursor-pointer"
                  >
                    <Settings className="w-3.5 h-3.5" />
                    前往系统与配置
                  </button>
                </PermissionGate>
              </div>
            ) : espError ? (
              <div className="rounded-xl border border-dashed border-[var(--border-strong)] bg-[var(--surface-inset)] p-8 text-center space-y-2">
                <div className="text-xs text-[var(--tone-amber-text)]">{espError}</div>
                <PermissionGate perm={PERMS.SYS_CREATOR_READ}>
                  <button
                    type="button"
                    onClick={() => navigate("/admin/settings")}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg theme-btn-secondary text-xs cursor-pointer"
                  >
                    <Settings className="w-3.5 h-3.5" />
                    前往系统与配置关联
                  </button>
                </PermissionGate>
              </div>
            ) : (
              <div
                data-tour="visibility-table"
                className="rounded-xl border border-[var(--border-subtle)] overflow-hidden"
              >
                <div className="overflow-x-auto max-h-[420px]">
                  <table className="w-full text-left border-collapse">
                    <thead className="sticky top-0 z-10 bg-[var(--modal-bg)]">
                      <tr className="theme-table-head text-xs">
                        <th className="py-2.5 px-3 w-9">
                          <input
                            type="checkbox"
                            checked={allCurrentPageSelected}
                            onChange={toggleSelectAllCurrentPage}
                            disabled={selectableCurrentPageIds.length === 0}
                            className="rounded cursor-pointer"
                          />
                        </th>
                        <th className="py-2.5 px-3">视频素材</th>
                        <th className="py-2.5 px-3 whitespace-nowrap">来源</th>
                        <th className="py-2.5 px-3 whitespace-nowrap">状态</th>
                        <th className="py-2.5 px-3 whitespace-nowrap">创建时间</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--border-subtle)] text-xs">
                      {espLoading ? (
                        <tr>
                          <td colSpan={5} className="py-10 text-center text-[var(--text-muted)]">
                            正在加载磁力金牛视频库...
                          </td>
                        </tr>
                      ) : espVideos.length === 0 ? (
                        <tr>
                          <td colSpan={5} className="py-10 text-center text-[var(--text-muted)]">
                            当前筛选条件下暂无视频素材
                          </td>
                        </tr>
                      ) : (
                        espVideos.map((v) => {
                          const isDeleted =
                            v.photo_status === 14 || v.visibility_status === "deleted";
                          const checked = selectedEspIds.includes(v.photo_id);
                          return (
                            <tr
                              key={v.photo_id}
                              onClick={() => {
                                if (!isDeleted) toggleSelectEsp(v.photo_id);
                              }}
                              className={`transition-colors ${
                                isDeleted
                                  ? "opacity-55 cursor-not-allowed bg-[var(--surface-inset)]"
                                  : checked
                                  ? "bg-[var(--surface-hover)] cursor-pointer"
                                  : "hover:bg-[var(--surface-hover)] cursor-pointer"
                              }`}
                            >
                              <td
                                className="py-2.5 px-3"
                                onClick={(e) => e.stopPropagation()}
                              >
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  disabled={isDeleted}
                                  onChange={() => toggleSelectEsp(v.photo_id)}
                                  className="rounded cursor-pointer"
                                />
                              </td>
                              <td className="py-2.5 px-3">
                                <div className="flex items-center gap-2.5 min-w-[260px]">
                                  {v.cover_url ? (
                                    <img
                                      src={v.cover_url}
                                      alt=""
                                      className="w-9 h-12 rounded-md object-cover shrink-0 border border-[var(--border-subtle)] bg-black/20"
                                    />
                                  ) : (
                                    <div className="w-9 h-12 rounded-md bg-[var(--surface-inset)] border border-[var(--border-subtle)] flex items-center justify-center shrink-0">
                                      <Film className="w-4 h-4 text-[var(--text-muted)]" />
                                    </div>
                                  )}
                                  <div className="min-w-0">
                                    <div className="font-medium text-[var(--text-main)] truncate max-w-[420px]">
                                      {v.photo_name || "未命名视频"}
                                    </div>
                                    <div className="font-mono text-[11px] text-[var(--accent-1)]">
                                      {v.photo_id}
                                    </div>
                                  </div>
                                </div>
                              </td>
                              <td className="py-2.5 px-3 whitespace-nowrap">
                                {v.photo_source === "10" ? (
                                  <StatusBadge variant="violet">个人主页</StatusBadge>
                                ) : v.photo_source === "0" ? (
                                  <StatusBadge variant="sky">本地上传</StatusBadge>
                                ) : (
                                  <StatusBadge variant="slate">
                                    {v.photo_source || "未知"}
                                  </StatusBadge>
                                )}
                              </td>
                              <td className="py-2.5 px-3 whitespace-nowrap">
                                {isDeleted ? (
                                  <StatusBadge variant="rose">已删除</StatusBadge>
                                ) : (
                                  <StatusBadge variant="emerald">正常</StatusBadge>
                                )}
                              </td>
                              <td className="py-2.5 px-3 whitespace-nowrap text-[var(--text-muted)]">
                                {formatEpochMs(v.create_time)}
                              </td>
                            </tr>
                          );
                        })
                      )}
                    </tbody>
                  </table>
                </div>

                {/* Pagination */}
                <div className="flex items-center justify-between px-3 py-2 border-t border-[var(--border-subtle)] bg-[var(--surface-inset)] text-xs text-[var(--text-muted)]">
                  <div className="flex items-center gap-3">
                    <span>共 {espTotal} 条</span>
                    {selectedEspIds.length > 0 && (
                      <button
                        type="button"
                        onClick={() => setSelectedEspIds([])}
                        className="text-[var(--accent-1)] hover:underline cursor-pointer"
                      >
                        清空已选 ({selectedEspIds.length})
                      </button>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={espPage <= 1 || espLoading}
                      onClick={() => setEspPage((p) => Math.max(1, p - 1))}
                      className="px-2 py-1 rounded theme-btn-secondary disabled:opacity-40 cursor-pointer"
                    >
                      上一页
                    </button>
                    <span>
                      第 {espPage} / {espTotalPages} 页
                    </span>
                    <button
                      type="button"
                      disabled={espPage >= espTotalPages || espLoading}
                      onClick={() => setEspPage((p) => p + 1)}
                      className="px-2 py-1 rounded theme-btn-secondary disabled:opacity-40 cursor-pointer"
                    >
                      下一页
                    </button>
                  </div>
                </div>
              </div>
            )}
          </div>
        ) : (
          <div className="space-y-2">
            <label className="block text-xs text-[var(--text-muted)]">
              视频素材 ID 列表（支持数字素材ID 或 3x 作品 ID，每行一个或逗号分隔，单批最多 {MAX_BATCH_DELETE} 条）
            </label>
            <textarea
              rows={7}
              value={photoIdsText}
              onChange={(e) => setPhotoIdsText(e.target.value)}
              placeholder={"5214887068029893305\n3x8abcdef123456"}
              className="w-full px-3.5 py-2.5 rounded-xl theme-input text-sm font-mono"
            />
            <div className="text-xs text-[var(--text-muted)]">
              已解析去重：<span className="font-semibold text-[var(--text-main)]">{manualParsedIds.length}</span> 条
              {manualParsedIds.length > MAX_BATCH_DELETE && (
                <span className="ml-2 text-[var(--tone-rose-text)]">
                  （超过单批上限 {MAX_BATCH_DELETE} 条，请精简后再执行）
                </span>
              )}
            </div>
          </div>
        )}

        <PermissionGate
          perm={PERMS.VISIBILITY_DELETE}
          fallback={
            <div className="text-xs text-[var(--text-muted)]">当前角色仅支持查看历史记录</div>
          }
        >
          <div className="flex items-center justify-between pt-2 border-t border-[var(--border-subtle)]">
            <div className="text-xs text-[var(--text-muted)]">
              已选待处理视频：
              <span className="font-bold text-[var(--text-main)] ml-1">
                {activeTargetIds.length}
              </span>{" "}
              条
            </div>
            <button
              type="button"
              onClick={() => void handleOpenDeletePreview()}
              disabled={previewLoading || activeTargetIds.length === 0}
              className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-xl border badge-rose hover:brightness-95 text-sm font-semibold disabled:opacity-50 cursor-pointer"
            >
              <Trash2 className="w-4 h-4" />
              {previewLoading
                ? "正在预检来源..."
                : `预览并执行删除（${activeTargetIds.length} 条）`}
            </button>
          </div>
        </PermissionGate>
      </GlassCard>

      {/* Delete Logs */}
      <GlassCard data-tour="visibility-logs" className="overflow-hidden">
        <div className="px-5 py-4 border-b border-[var(--border-subtle)] flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <h3 className="text-base font-bold text-[var(--text-main)]">
            视频删除操作记录（已同步素材台账）
          </h3>
          <div className="flex flex-wrap items-center gap-2">
            <select
              value={logsAccountFilter}
              onChange={(e) => {
                setLogsAccountFilter(e.target.value);
                setLogsPage(1);
              }}
              className="px-2.5 py-1.5 rounded-xl theme-select text-xs"
            >
              <option value="">全部创作者账号</option>
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.label}
                </option>
              ))}
            </select>
            <select
              value={logsStatusFilter}
              onChange={(e) => {
                setLogsStatusFilter(e.target.value);
                setLogsPage(1);
              }}
              className="px-2.5 py-1.5 rounded-xl theme-select text-xs"
            >
              <option value="">全部结果</option>
              <option value="success">成功</option>
              <option value="failed">失败</option>
            </select>
            <input
              type="text"
              value={logsPhotoSearch}
              onChange={(e) => {
                setLogsPhotoSearch(e.target.value);
                setLogsPage(1);
              }}
              placeholder="按素材 ID 筛选..."
              className="px-2.5 py-1.5 rounded-xl theme-input text-xs w-44"
            />
          </div>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="theme-table-head text-xs">
                <th className="py-3 px-4 whitespace-nowrap">时间</th>
                <th className="py-3 px-4 whitespace-nowrap">品牌</th>
                <th className="py-3 px-4 whitespace-nowrap">创作者账号</th>
                <th className="py-3 px-4 whitespace-nowrap">素材 ID</th>
                <th className="py-3 px-4 whitespace-nowrap">执行动作</th>
                <th className="py-3 px-4 whitespace-nowrap">操作人</th>
                <th className="py-3 px-4 whitespace-nowrap">执行结果</th>
                <th className="py-3 px-4">步骤明细 / 错误信息</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)] text-xs">
              {logs.length === 0 ? (
                <tr>
                  <td colSpan={8} className="py-8 text-center text-[var(--text-muted)]">
                    暂无视频删除操作记录
                  </td>
                </tr>
              ) : (
                logs.map((log) => {
                  const brandInfo = log.brand_id ? brandMap.get(log.brand_id) : undefined;
                  const bName = log.brand_name || brandInfo?.name;
                  return (
                    <tr key={log.id} className="hover:bg-[var(--surface-hover)] transition-colors">
                      <td className="py-3 px-4 text-[var(--text-muted)] whitespace-nowrap">
                        {formatDateTime(log.created_at)}
                      </td>
                      <td className="py-3 px-4 whitespace-nowrap">
                        {bName ? (
                          <span className="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full border badge-violet font-medium">
                            <span
                              className="w-1.5 h-1.5 rounded-full shrink-0"
                              style={{
                                backgroundColor: brandInfo?.accent_color || "var(--accent-1)",
                              }}
                            />
                            {bName}
                          </span>
                        ) : (
                          <span className="text-[var(--text-muted)]">—</span>
                        )}
                      </td>
                      <td className="py-3 px-4 whitespace-nowrap text-[var(--text-secondary)]">
                        {log.creator_account_label ||
                          (log.creator_account_id ? `#${log.creator_account_id}` : "—")}
                      </td>
                      <td className="py-3 px-4 font-mono text-[var(--accent-1)] font-medium whitespace-nowrap">
                        {log.photo_id}
                      </td>
                      <td className="py-3 px-4 whitespace-nowrap">
                        {renderActionBadge(log.action)}
                      </td>
                      <td className="py-3 px-4 whitespace-nowrap text-[var(--text-secondary)]">
                        {log.operator_name ||
                          (log.operator_id ? `#${log.operator_id}` : "—")}
                      </td>
                      <td className="py-3 px-4 whitespace-nowrap">
                        <StatusBadge
                          variant={log.result_status === "success" ? "emerald" : "rose"}
                          icon={
                            log.result_status === "success" ? (
                              <CheckCircle2 className="w-3 h-3" />
                            ) : (
                              <XCircle className="w-3 h-3" />
                            )
                          }
                        >
                          {log.result_status === "success" ? "成功" : "失败"}
                        </StatusBadge>
                      </td>
                      <td className="py-3 px-4 text-[var(--text-muted)] max-w-md">
                        <TruncatedText text={log.error_message} className="block" />
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
        {logsTotal > 20 && (
          <div className="flex items-center justify-between px-4 py-3 border-t border-[var(--border-subtle)] text-xs text-[var(--text-muted)]">
            <span>共 {logsTotal} 条记录</span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={logsPage <= 1}
                onClick={() => setLogsPage((p) => Math.max(1, p - 1))}
                className="px-2.5 py-1 rounded theme-btn-secondary disabled:opacity-40 cursor-pointer"
              >
                上一页
              </button>
              <span>
                第 {logsPage} / {logsTotalPages} 页
              </span>
              <button
                type="button"
                disabled={logsPage >= logsTotalPages}
                onClick={() => setLogsPage((p) => p + 1)}
                className="px-2.5 py-1 rounded theme-btn-secondary disabled:opacity-40 cursor-pointer"
              >
                下一页
              </button>
            </div>
          </div>
        )}
      </GlassCard>

      {/* Pre-flight Delete Preview & Strong Confirmation Modal */}
      <Modal
        open={previewOpen}
        onClose={() => {
          if (!deleting) setPreviewOpen(false);
        }}
        title={deleteResult ? "批量删除执行结果" : "批量删除前预检与高危二次确认"}
        subtitle={
          previewData
            ? `操作账号：${previewData.creator_account_label} · 共 ${previewData.total} 条`
            : undefined
        }
        maxWidthClass="max-w-3xl"
      >
        {previewData && (
          <div className="space-y-4">
            {!deleteResult ? (
              <>
                <div className="rounded-xl border border-[var(--tone-rose-text)]/30 bg-[var(--badge-rose-bg)] p-3.5 flex items-start gap-2.5 text-xs text-[var(--tone-rose-text)]">
                  <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                  <div className="space-y-1">
                    <div className="font-semibold">
                      高危操作提示：创作者平台删除后作品将被永久移除且不可恢复！
                    </div>
                    <div>
                      本地上传来源将先自动调用磁力金牛「同步主页」，随后从快手创作者平台删除；个人主页来源将直接删除。
                    </div>
                  </div>
                </div>

                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-xs">
                  <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-3">
                    <div className="text-[var(--text-muted)]">可执行总数</div>
                    <div className="text-lg font-bold text-[var(--text-main)] mt-0.5">
                      {previewData.executable_count}
                    </div>
                  </div>
                  <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-3">
                    <div className="text-[var(--text-muted)]">先同步主页再删</div>
                    <div className="text-lg font-bold text-[var(--tone-sky-text)] mt-0.5">
                      {previewData.sync_and_delete_count}
                    </div>
                  </div>
                  <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-3">
                    <div className="text-[var(--text-muted)]">主页直接删除</div>
                    <div className="text-lg font-bold text-[var(--tone-rose-text)] mt-0.5">
                      {previewData.delete_only_count}
                    </div>
                  </div>
                  <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-3">
                    <div className="text-[var(--text-muted)]">已删除跳过</div>
                    <div className="text-lg font-bold text-[var(--text-muted)] mt-0.5">
                      {previewData.skip_count}
                    </div>
                  </div>
                </div>

                <div className="max-h-72 overflow-y-auto rounded-xl border border-[var(--border-subtle)] divide-y divide-[var(--border-subtle)]">
                  {previewData.items.map((item) => (
                    <div
                      key={item.photo_id}
                      className="p-3 flex items-center justify-between gap-3 text-xs bg-[var(--surface-inset)]"
                    >
                      <div className="flex items-center gap-2.5 min-w-0">
                        {item.cover_url ? (
                          <img
                            src={item.cover_url}
                            alt=""
                            className="w-8 h-10 rounded object-cover shrink-0 border border-[var(--border-subtle)]"
                          />
                        ) : (
                          <div className="w-8 h-10 rounded bg-[var(--surface)] border border-[var(--border-subtle)] flex items-center justify-center shrink-0">
                            <Layers className="w-3.5 h-3.5 text-[var(--text-muted)]" />
                          </div>
                        )}
                        <div className="min-w-0">
                          <div className="font-medium text-[var(--text-main)] truncate max-w-[280px]">
                            {item.photo_name || item.photo_id}
                          </div>
                          <div className="font-mono text-[11px] text-[var(--text-muted)]">
                            {item.photo_id}
                          </div>
                          {item.note && (
                            <div
                              className={`text-[11px] mt-0.5 ${
                                item.can_execute
                                  ? "text-[var(--text-muted)]"
                                  : "text-[var(--tone-amber-text)]"
                              }`}
                            >
                              {item.note}
                            </div>
                          )}
                        </div>
                      </div>
                      <div className="shrink-0">
                        {item.planned_action === "sync_and_delete" ? (
                          <StatusBadge variant="sky">先同步主页再删除</StatusBadge>
                        ) : item.planned_action === "delete_only" ? (
                          <StatusBadge variant="rose">直接从主页删除</StatusBadge>
                        ) : (
                          <StatusBadge variant="slate">已删除（跳过）</StatusBadge>
                        )}
                      </div>
                    </div>
                  ))}
                </div>

                {previewData.executable_count > 0 ? (
                  <div className="rounded-xl border border-[var(--border-strong)] bg-[var(--surface-inset)] p-3.5 space-y-2">
                    <label className="block text-xs font-medium text-[var(--text-main)]">
                      为防止误删，请输入待永久删除的视频总条数{" "}
                      <span className="font-mono font-bold text-[var(--tone-rose-text)]">
                        {previewData.executable_count}
                      </span>{" "}
                      以解锁执行按钮：
                    </label>
                    <input
                      type="number"
                      value={confirmCountInput}
                      onChange={(e) => setConfirmCountInput(e.target.value)}
                      placeholder={`请输入 ${previewData.executable_count}`}
                      className="w-full px-3.5 py-2 rounded-xl theme-input text-sm font-mono"
                    />
                  </div>
                ) : (
                  <div className="text-xs text-[var(--tone-amber-text)] text-center py-2">
                    没有可执行的删除条目（请检查视频是否已删除或是否已配置金牛网页同步 Cookie）
                  </div>
                )}

                <div className="flex justify-end gap-2 pt-1">
                  <button
                    type="button"
                    disabled={deleting}
                    onClick={() => setPreviewOpen(false)}
                    className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    disabled={
                      deleting ||
                      previewData.executable_count <= 0 ||
                      Number(confirmCountInput.trim()) !== previewData.executable_count
                    }
                    onClick={() => void handleConfirmBatchDelete()}
                    className="inline-flex items-center gap-1.5 px-5 py-2 rounded-xl border badge-rose font-semibold text-sm disabled:opacity-45 cursor-pointer"
                  >
                    <Trash2 className="w-4 h-4" />
                    {deleting
                      ? "正在限速执行删除..."
                      : `确认永久删除（${previewData.executable_count} 条）`}
                  </button>
                </div>
              </>
            ) : (
              <>
                <div className="grid grid-cols-3 gap-2.5 text-xs">
                  <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-3">
                    <div className="text-[var(--text-muted)]">删除成功</div>
                    <div className="text-lg font-bold text-[var(--tone-emerald-text)] mt-0.5">
                      {deleteResult.success_count}
                    </div>
                  </div>
                  <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-3">
                    <div className="text-[var(--text-muted)]">跳过</div>
                    <div className="text-lg font-bold text-[var(--text-muted)] mt-0.5">
                      {deleteResult.skipped_count}
                    </div>
                  </div>
                  <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-3">
                    <div className="text-[var(--text-muted)]">失败</div>
                    <div className="text-lg font-bold text-[var(--tone-rose-text)] mt-0.5">
                      {deleteResult.failed_count}
                    </div>
                  </div>
                </div>

                <div className="max-h-72 overflow-y-auto rounded-xl border border-[var(--border-subtle)] divide-y divide-[var(--border-subtle)]">
                  {deleteResult.results.map((r) => (
                    <div
                      key={r.photo_id}
                      className="p-3 flex items-center justify-between gap-3 text-xs bg-[var(--surface-inset)]"
                    >
                      <div className="min-w-0">
                        <div className="font-mono text-[var(--text-main)] font-medium">
                          {r.photo_id}
                        </div>
                        <div className="text-[11px] text-[var(--text-muted)] mt-0.5">
                          {r.error_message || r.step_detail || "—"}
                        </div>
                      </div>
                      <div className="shrink-0 flex items-center gap-2">
                        <VisibilityStatusBadge status={r.visibility_status} />
                        <StatusBadge
                          variant={
                            r.result_status === "success"
                              ? "emerald"
                              : r.result_status === "skipped"
                              ? "slate"
                              : "rose"
                          }
                        >
                          {r.result_status === "success"
                            ? "成功"
                            : r.result_status === "skipped"
                            ? "已跳过"
                            : "失败"}
                        </StatusBadge>
                      </div>
                    </div>
                  ))}
                </div>

                <div className="flex justify-end">
                  <button
                    type="button"
                    onClick={() => setPreviewOpen(false)}
                    className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold cursor-pointer"
                  >
                    完成
                  </button>
                </div>
              </>
            )}
          </div>
        )}
      </Modal>

      {/* Creator Delete Recovery Confirmation Modal */}
      <Modal
        open={deleteRecoveryModalOpen}
        onClose={() => setDeleteRecoveryModalOpen(false)}
        title="确认补跑视频删除"
      >
        <div className="space-y-4 text-xs">
          <label className="inline-flex items-center gap-2 cursor-pointer text-[var(--text-main)]">
            <input
              type="checkbox"
              checked={
                Boolean(pendingDeleteRecovery?.items.length) &&
                selectedRecoveryLogIds.length === pendingDeleteRecovery?.items.length
              }
              onChange={(e) => {
                if (!pendingDeleteRecovery) return;
                setSelectedRecoveryLogIds(
                  e.target.checked ? pendingDeleteRecovery.items.map((x) => x.log_id) : []
                );
              }}
              className="accent-[var(--accent-1)]"
            />
            全选（已选 {selectedRecoveryLogIds.length} / {pendingDeleteRecovery?.total || 0} 条）
          </label>

          <div className="max-h-72 overflow-y-auto space-y-2 pr-1">
            {(pendingDeleteRecovery?.items || []).map((it) => {
              const checked = selectedRecoveryLogIds.includes(it.log_id);
              return (
                <label
                  key={it.log_id}
                  className="flex items-start gap-2.5 p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-alt)] cursor-pointer"
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() =>
                      setSelectedRecoveryLogIds((prev) =>
                        prev.includes(it.log_id)
                          ? prev.filter((id) => id !== it.log_id)
                          : [...prev, it.log_id]
                      )
                    }
                    className="mt-0.5 accent-[var(--accent-1)]"
                  />
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-mono font-semibold text-[var(--text-main)]">
                        {it.photo_id}
                      </span>
                      {renderActionBadge(it.action)}
                      <StatusBadge variant={it.account_active ? "emerald" : "rose"}>
                        {it.creator_account_label} · {it.account_active ? "已恢复" : "未恢复"}
                      </StatusBadge>
                    </div>
                    {it.error_message && (
                      <div className="text-[11px] text-rose-400 truncate">{it.error_message}</div>
                    )}
                  </div>
                </label>
              );
            })}
          </div>

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              disabled={deleteRecoverySubmitting || selectedRecoveryLogIds.length === 0}
              onClick={() => void handleConfirmDeleteRecovery(true)}
              className="px-3.5 py-2 rounded-xl theme-btn-secondary cursor-pointer disabled:opacity-50"
            >
              忽略所选
            </button>
            <button
              type="button"
              disabled={
                deleteRecoverySubmitting ||
                selectedRecoveryLogIds.length === 0 ||
                (pendingDeleteRecovery?.items || [])
                  .filter((it) => selectedRecoveryLogIds.includes(it.log_id))
                  .some((it) => !it.account_active)
              }
              onClick={() => void handleConfirmDeleteRecovery(false)}
              className="px-4 py-2 rounded-xl theme-btn-primary font-semibold cursor-pointer disabled:opacity-50"
            >
              {deleteRecoverySubmitting ? "补删中..." : "确认补删"}
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
