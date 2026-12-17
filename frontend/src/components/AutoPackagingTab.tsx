import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Bot,
  Calendar,
  ChevronDown,
  ChevronUp,
  Copy,
  Edit3,
  History,
  Loader2,
  Play,
  Plus,
  SlidersHorizontal,
  Sparkles,
  Trash2,
} from "lucide-react";
import { useConfirm } from "@/components/ConfirmDialog";
import { DateRangePicker } from "@/components/DateRangePicker";
import { GlassCard } from "@/components/GlassCard";
import { Modal } from "@/components/Modal";
import { PermissionGate } from "@/components/PermissionGate";
import { StatusBadge } from "@/components/StatusBadge";
import { useToast } from "@/components/Toast";
import { api, unwrapList } from "@/lib/api";
import { formatBalance, formatDateTime, getPackagingKindLabel } from "@/lib/format";
import { PERMS } from "@/lib/permissions";
import type {
  AutoPackagingDryRunResponse,
  AutoPackagingRule,
  AutoPackagingRuleUpsertPayload,
  AutoPackagingRun,
  BrandTreeItem,
  CommentGroup,
  MaterialMetricsSnapshot,
  MetricDateMode,
  MetricFilters,
  MetricSortBy,
  OAuthAccountOption,
  PackagingModeOrderPayload,
  YunyekaAccountInfo,
  YunyekaGoodsMapping,
} from "@/types/api";

interface AutoPackagingTabProps {
  brandTree: BrandTreeItem[];
  oauthAccounts: OAuthAccountOption[];
  goodsMappings: YunyekaGoodsMapping[];
  groups: CommentGroup[];
  yunyekaInfo: YunyekaAccountInfo | null;
  onRefreshPackagingDeps: () => Promise<void>;
  onOrdersCreated?: () => Promise<void>;
  refreshSignal?: number;
}

type EditableNumber = number | "";

interface RuleModeConfigState {
  orderNum: EditableNumber;
  allocations: Record<number, EditableNumber>;
}

type MetricKey = keyof MetricFilters;

interface MetricRangeInputState {
  min: string;
  max: string;
}

const ALL_METRIC_KEYS: MetricKey[] = [
  "cost_total",
  "gmv",
  "roi",
  "order_count",
  "impressions",
  "clicks",
  "ctr",
  "cvr",
  "cpm",
  "play_3s_rate",
  "play_5s_rate",
  "play_end_rate",
];

const METRIC_DATE_MODE_OPTIONS: Array<{ value: MetricDateMode; label: string }> = [
  { value: "today", label: "今日指标" },
  { value: "yesterday", label: "昨日指标" },
  { value: "recent_3d", label: "近 3 天指标" },
  { value: "recent_7d", label: "近 7 天指标" },
  { value: "recent_30d", label: "近 30 天指标" },
  { value: "follow_rule_date", label: "跟随素材创建日期" },
];

const METRIC_SORT_OPTIONS: Array<{ value: MetricSortBy; label: string }> = [
  { value: "cost_desc", label: "消耗从高到低（默认）" },
  { value: "gmv_desc", label: "GMV 从高到低" },
  { value: "roi_desc", label: "ROI 从高到低" },
  { value: "create_time_desc", label: "最新创建优先" },
];

const ADVANCED_METRIC_DEFS: Array<{
  key: MetricKey;
  label: string;
  unit: string;
  step: string;
  minPlaceholder: string;
  maxPlaceholder: string;
}> = [
  { key: "gmv", label: "成交 GMV", unit: "¥", step: "0.01", minPlaceholder: "最小 GMV", maxPlaceholder: "最大 GMV" },
  { key: "roi", label: "成交 ROI", unit: "", step: "0.01", minPlaceholder: "最小 ROI", maxPlaceholder: "最大 ROI" },
  { key: "order_count", label: "成交订单数", unit: "单", step: "1", minPlaceholder: "最少订单", maxPlaceholder: "最多订单" },
  { key: "impressions", label: "曝光量", unit: "", step: "1", minPlaceholder: "最小曝光", maxPlaceholder: "最大曝光" },
  { key: "clicks", label: "点击量", unit: "", step: "1", minPlaceholder: "最小点击", maxPlaceholder: "最大点击" },
  { key: "ctr", label: "点击率 CTR", unit: "%", step: "0.01", minPlaceholder: "最小 %", maxPlaceholder: "最大 %" },
  { key: "cvr", label: "转化率 CVR", unit: "%", step: "0.01", minPlaceholder: "最小 %", maxPlaceholder: "最大 %" },
  { key: "cpm", label: "千次曝光成本 CPM", unit: "¥", step: "0.01", minPlaceholder: "最小 ¥", maxPlaceholder: "最大 ¥" },
  { key: "play_3s_rate", label: "3s 完播率", unit: "%", step: "0.1", minPlaceholder: "最小 %", maxPlaceholder: "最大 %" },
  { key: "play_5s_rate", label: "5s 完播率", unit: "%", step: "0.1", minPlaceholder: "最小 %", maxPlaceholder: "最大 %" },
  { key: "play_end_rate", label: "完播率", unit: "%", step: "0.1", minPlaceholder: "最小 %", maxPlaceholder: "最大 %" },
];

const METRIC_LABEL_MAP: Record<MetricKey, { label: string; unit: string }> = {
  cost_total: { label: "消耗", unit: "¥" },
  gmv: { label: "GMV", unit: "¥" },
  roi: { label: "ROI", unit: "" },
  order_count: { label: "订单", unit: "单" },
  impressions: { label: "曝光", unit: "" },
  clicks: { label: "点击", unit: "" },
  ctr: { label: "CTR", unit: "%" },
  cvr: { label: "CVR", unit: "%" },
  cpm: { label: "CPM", unit: "¥" },
  play_3s_rate: { label: "3s完播率", unit: "%" },
  play_5s_rate: { label: "5s完播率", unit: "%" },
  play_end_rate: { label: "完播率", unit: "%" },
};

function createEmptyMetricInputs(): Record<MetricKey, MetricRangeInputState> {
  return {
    cost_total: { min: "", max: "" },
    gmv: { min: "", max: "" },
    roi: { min: "", max: "" },
    order_count: { min: "", max: "" },
    impressions: { min: "", max: "" },
    clicks: { min: "", max: "" },
    ctr: { min: "", max: "" },
    cvr: { min: "", max: "" },
    cpm: { min: "", max: "" },
    play_3s_rate: { min: "", max: "" },
    play_5s_rate: { min: "", max: "" },
    play_end_rate: { min: "", max: "" },
  };
}

function metricInputsFromRule(filters?: MetricFilters | null): Record<MetricKey, MetricRangeInputState> {
  const base = createEmptyMetricInputs();
  if (!filters) return base;
  for (const key of ALL_METRIC_KEYS) {
    const f = filters[key];
    if (!f) continue;
    base[key] = {
      min: f.min !== undefined && f.min !== null ? String(f.min) : "",
      max: f.max !== undefined && f.max !== null ? String(f.max) : "",
    };
  }
  return base;
}

function formatMetricRangeBadge(key: MetricKey, range?: { min?: number | null; max?: number | null }): string | null {
  if (!range) return null;
  const hasMin = range.min !== undefined && range.min !== null;
  const hasMax = range.max !== undefined && range.max !== null;
  if (!hasMin && !hasMax) return null;
  const meta = METRIC_LABEL_MAP[key];
  const prefix = meta.unit === "¥" ? "¥" : "";
  const suffix = meta.unit && meta.unit !== "¥" ? meta.unit : "";
  if (hasMin && hasMax) {
    return `${meta.label} ${prefix}${range.min}${suffix}~${prefix}${range.max}${suffix}`;
  }
  if (hasMin) {
    return `${meta.label} ≥ ${prefix}${range.min}${suffix}`;
  }
  return `${meta.label} ≤ ${prefix}${range.max}${suffix}`;
}

function getMetricDateModeLabel(mode?: string): string {
  return METRIC_DATE_MODE_OPTIONS.find((o) => o.value === mode)?.label || "近 7 天指标";
}

function getMetricSortLabel(sortBy?: string): string {
  return METRIC_SORT_OPTIONS.find((o) => o.value === sortBy)?.label || "消耗从高到低";
}

function getRunStatusBadgeMeta(run: AutoPackagingRun): {
  variant: "emerald" | "amber" | "rose" | "slate";
  label: string;
} {
  if (run.trigger_type === "dry_run") {
    const hasErr =
      run.status !== "success" || Boolean(run.error_message && run.error_message.trim());
    return { variant: hasErr ? "rose" : "emerald", label: "试运行" };
  }
  switch (run.status) {
    case "success":
      return { variant: "emerald", label: "执行成功" };
    case "partial":
      return { variant: "amber", label: "部分成功" };
    case "running":
      return { variant: "amber", label: "排队下单中" };
    case "paused_balance":
      return { variant: "rose", label: "余额不足暂停（待恢复续单）" };
    case "failed":
      return { variant: "rose", label: "执行失败" };
    default:
      return { variant: "slate", label: run.status };
  }
}

function parseEditableInt(raw: string): EditableNumber {
  if (raw.trim() === "") return "";
  const n = Number(raw);
  if (!Number.isFinite(n)) return "";
  return n < 0 ? 0 : Math.floor(n);
}

function parseKeywordsInput(raw: string): string[] {
  return Array.from(
    new Set(
      raw
        .split(/[,，\n]+/)
        .map((s) => s.trim())
        .filter(Boolean)
    )
  );
}

function validateModeOrderCount(
  goods: YunyekaGoodsMapping | undefined,
  count: EditableNumber
): string | null {
  if (!goods) return "请选择嗨创商品";
  if (typeof count !== "number" || !Number.isFinite(count) || count < 1) {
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

export function AutoPackagingTab({
  brandTree,
  oauthAccounts,
  goodsMappings,
  groups,
  yunyekaInfo,
  onRefreshPackagingDeps,
  onOrdersCreated,
  refreshSignal,
}: AutoPackagingTabProps) {
  const { showToast } = useToast();
  const confirm = useConfirm();

  const [rules, setRules] = useState<AutoPackagingRule[]>([]);
  const [loading, setLoading] = useState(true);

  // Modal states
  const [editorOpen, setEditorOpen] = useState(false);
  const [editingRule, setEditingRule] = useState<AutoPackagingRule | null>(null);
  const [savingRule, setSavingRule] = useState(false);

  // Rule form fields
  const [name, setName] = useState("");
  const [brandId, setBrandId] = useState<string>("");
  const [spuId, setSpuId] = useState<string>("");
  const [selectedAccountIds, setSelectedAccountIds] = useState<number[]>([]);
  const [includeText, setIncludeText] = useState("");
  const [excludeText, setExcludeText] = useState("");
  const [dateMode, setDateMode] = useState<"recent_days" | "fixed_range">("recent_days");
  const [recentDays, setRecentDays] = useState<EditableNumber>(7);
  const [fixedStartDate, setFixedStartDate] = useState("");
  const [fixedEndDate, setFixedEndDate] = useState("");
  const [metricDateMode, setMetricDateMode] = useState<MetricDateMode>("recent_7d");
  const [metricSortBy, setMetricSortBy] = useState<MetricSortBy>("cost_desc");
  const [metricInputs, setMetricInputs] = useState<Record<MetricKey, MetricRangeInputState>>(
    createEmptyMetricInputs
  );
  const [advancedMetricsOpen, setAdvancedMetricsOpen] = useState(false);
  const [selectedModeKeys, setSelectedModeKeys] = useState<string[]>([]);
  const [modeConfigs, setModeConfigs] = useState<Record<string, RuleModeConfigState>>({});
  const [autoReplyEnabled, setAutoReplyEnabled] = useState(true);
  const [intervalMinutes, setIntervalMinutes] = useState<EditableNumber>(30);

  // Busy & inspection modals
  const [busyRuleId, setBusyRuleId] = useState<number | null>(null);
  const [busyAction, setBusyAction] = useState<{
    ruleId: number;
    ruleName: string;
    kind: "dry_run" | "run_now";
  } | null>(null);
  const [dryRunResult, setDryRunResult] = useState<AutoPackagingDryRunResponse | null>(null);
  const [dryRunRuleRef, setDryRunRuleRef] = useState<AutoPackagingRule | null>(null);
  const [runsModalRule, setRunsModalRule] = useState<AutoPackagingRule | null>(null);
  const [runsList, setRunsList] = useState<AutoPackagingRun[]>([]);
  const [runsLoading, setRunsLoading] = useState(false);
  const [expandedRunId, setExpandedRunId] = useState<number | null>(null);

  const loadRules = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.get<{ items: AutoPackagingRule[] }>("/api/v1/automation/rules", {
        page: 1,
        page_size: 100,
      });
      setRules(unwrapList<AutoPackagingRule>(res).items);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "加载自动化规则失败", "error");
    } finally {
      setLoading(false);
    }
  }, [showToast]);

  useEffect(() => {
    void loadRules();
  }, [loadRules]);

  useEffect(() => {
    if (refreshSignal && refreshSignal > 0) {
      void loadRules();
    }
  }, [refreshSignal, loadRules]);

  const accountsForSelectedBrand = useMemo(() => {
    if (!brandId) return oauthAccounts;
    const bid = Number(brandId);
    return oauthAccounts.filter((a) => a.brand_id == null || a.brand_id === bid);
  }, [oauthAccounts, brandId]);

  const spusForSelectedBrand = useMemo(() => {
    if (!brandId) return [];
    const bid = Number(brandId);
    return brandTree.find((b) => b.id === bid)?.spus || [];
  }, [brandTree, brandId]);

  const compatibleCrudeGroups = useMemo(() => {
    const bid = brandId ? Number(brandId) : null;
    const sid = spuId ? Number(spuId) : null;
    const byType = groups.filter((g) => g.package_type === "crude");
    if (bid == null || sid == null) {
      return [];
    }
    const filtered = byType.filter(
      (g) =>
        (g.brand_id === bid && g.spu_id === sid) ||
        (g.brand_id === bid && g.spu_id == null) ||
        (g.brand_id == null && g.spu_id == null)
    );
    const items = filtered.map((g) => {
      const priority =
        g.brand_id === bid && g.spu_id === sid
          ? 1
          : g.brand_id === bid && g.spu_id == null
          ? 2
          : 3;
      return { group: g, priority };
    });
    items.sort((a, b) => a.priority - b.priority || a.group.id - b.group.id);
    return items;
  }, [groups, brandId, spuId]);

  const pruneIncompatibleAllocations = useCallback(
    (nextBrandId: string, nextSpuId: string) => {
      const bid = nextBrandId ? Number(nextBrandId) : null;
      const sid = nextSpuId ? Number(nextSpuId) : null;
      const validIds = new Set<number>();
      if (bid != null && sid != null) {
        for (const g of groups) {
          if (g.package_type !== "crude") continue;
          if (
            (g.brand_id === bid && g.spu_id === sid) ||
            (g.brand_id === bid && g.spu_id == null) ||
            (g.brand_id == null && g.spu_id == null)
          ) {
            validIds.add(g.id);
          }
        }
      }
      setModeConfigs((prev) => {
        const next: Record<string, RuleModeConfigState> = {};
        for (const [key, cfg] of Object.entries(prev)) {
          const nextAlloc: Record<number, EditableNumber> = {};
          for (const [gidStr, cnt] of Object.entries(cfg.allocations)) {
            const gid = Number(gidStr);
            if (validIds.has(gid)) {
              nextAlloc[gid] = cnt;
            }
          }
          next[key] = { ...cfg, allocations: nextAlloc };
        }
        return next;
      });
    },
    [groups]
  );

  const selectableMappings = useMemo(
    () => goodsMappings.filter((gm) => gm.packaging_kind !== "image_comment"),
    [goodsMappings]
  );

  const openCreateModal = () => {
    setEditingRule(null);
    const defaultBrand = brandTree[0]?.id ? String(brandTree[0].id) : "";
    setBrandId(defaultBrand);
    setSpuId("");
    setName("");
    setSelectedAccountIds([]);
    setIncludeText("");
    setExcludeText("");
    setDateMode("recent_days");
    setRecentDays(7);
    setFixedStartDate("");
    setFixedEndDate("");
    setMetricDateMode("recent_7d");
    setMetricSortBy("cost_desc");
    setMetricInputs(createEmptyMetricInputs());
    setAdvancedMetricsOpen(false);
    setSelectedModeKeys([]);
    setModeConfigs({});
    setAutoReplyEnabled(true);
    setIntervalMinutes(30);
    setEditorOpen(true);
    void onRefreshPackagingDeps();
  };

  const openEditModal = (rule: AutoPackagingRule) => {
    setEditingRule(rule);
    setName(rule.name);
    setBrandId(rule.brand_id != null ? String(rule.brand_id) : "");
    setSpuId(rule.spu_id != null ? String(rule.spu_id) : "");
    setSelectedAccountIds(rule.oauth_account_ids || []);
    setIncludeText((rule.include_keywords || []).join(", "));
    setExcludeText((rule.exclude_keywords || []).join(", "));
    setDateMode(rule.date_mode === "fixed_range" ? "fixed_range" : "recent_days");
    setRecentDays(rule.recent_days || 7);
    setFixedStartDate(rule.fixed_start_date || "");
    setFixedEndDate(rule.fixed_end_date || "");
    setMetricDateMode((rule.metric_date_mode as MetricDateMode) || "recent_7d");
    setMetricSortBy((rule.metric_sort_by as MetricSortBy) || "cost_desc");
    setMetricInputs(metricInputsFromRule(rule.metric_filters));
    setAdvancedMetricsOpen(false);
    const nextKeys: string[] = [];
    const nextCfgs: Record<string, RuleModeConfigState> = {};
    for (const m of rule.modes_config || []) {
      if (!m.yunyeka_goods_id) continue;
      const key = `goods:${m.yunyeka_goods_id}`;
      nextKeys.push(key);
      const allocs: Record<number, number> = {};
      for (const a of m.group_allocations || []) {
        allocs[a.group_id] = a.count;
      }
      nextCfgs[key] = {
        orderNum: m.order_num || m.comment_count || 10,
        allocations: allocs,
      };
    }
    setSelectedModeKeys(nextKeys);
    setModeConfigs(nextCfgs);
    setAutoReplyEnabled(rule.auto_reply_enabled);
    setIntervalMinutes(Math.max(30, rule.interval_minutes || 30));
    setEditorOpen(true);
    void onRefreshPackagingDeps();
  };

  const activeAdvancedFilterCount = useMemo(() => {
    let count = 0;
    for (const def of ADVANCED_METRIC_DEFS) {
      const inp = metricInputs[def.key];
      if (inp && (inp.min.trim() !== "" || inp.max.trim() !== "")) {
        count += 1;
      }
    }
    if (metricSortBy !== "cost_desc") count += 1;
    return count;
  }, [metricInputs, metricSortBy]);

  const updateMetricInput = (key: MetricKey, bound: "min" | "max", val: string) => {
    setMetricInputs((prev) => ({
      ...prev,
      [key]: { ...prev[key], [bound]: val },
    }));
  };

  const clearAdvancedMetrics = () => {
    setMetricInputs((prev) => {
      const next = { ...prev };
      for (const def of ADVANCED_METRIC_DEFS) {
        next[def.key] = { min: "", max: "" };
      }
      return next;
    });
    setMetricSortBy("cost_desc");
  };

  const toggleModeKey = (key: string, gm: YunyekaGoodsMapping) => {
    setSelectedModeKeys((prev) =>
      prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]
    );
    setModeConfigs((prev) => {
      if (prev[key]) return prev;
      return {
        ...prev,
        [key]: { orderNum: Math.max(1, gm.goods_min_num || 1), allocations: {} },
      };
    });
  };

  const toggleRuleGroup = (key: string, gm: YunyekaGoodsMapping, gid: number) => {
    setModeConfigs((prev) => {
      const cur = prev[key] || { orderNum: gm.goods_min_num || 1, allocations: {} };
      const nextAlloc = { ...cur.allocations };
      if (gid in nextAlloc) {
        delete nextAlloc[gid];
      } else {
        const isFirst = Object.keys(nextAlloc).length === 0;
        const maxCap = Math.min(200, gm.goods_max_num || 200);
        const defaultCount = isFirst
          ? Math.min(maxCap, Math.max(1, gm.goods_min_num || 1))
          : Math.min(maxCap, Math.max(1, gm.goods_beishu || 1));
        nextAlloc[gid] = defaultCount;
      }
      return { ...prev, [key]: { ...cur, allocations: nextAlloc } };
    });
  };

  const handleSaveRule = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) {
      showToast("请输入规则名称", "warning");
      return;
    }
    if (!brandId) {
      showToast("请选择所属品牌", "warning");
      return;
    }
    if (!spuId) {
      showToast("请先选择归属商品", "warning");
      return;
    }
    if (selectedAccountIds.length === 0) {
      showToast("请至少选择一个磁力金牛账户", "warning");
      return;
    }
    if (selectedModeKeys.length === 0) {
      showToast("请至少选择一种包装方式", "warning");
      return;
    }

    const modesPayload: PackagingModeOrderPayload[] = [];
    for (const key of selectedModeKeys) {
      const gm = selectableMappings.find((m) => `goods:${m.goods_id}` === key);
      if (!gm) continue;
      const cfg = modeConfigs[key] || { orderNum: gm.goods_min_num || 1, allocations: {} };
      if (gm.requires_comments) {
        const rawEntries = Object.entries(cfg.allocations);
        if (rawEntries.length === 0) {
          showToast(`「${gm.display_name}」请至少勾选一个评论分组`, "warning");
          return;
        }
        if (rawEntries.some(([, cnt]) => typeof cnt !== "number" || !Number.isFinite(cnt) || cnt < 1)) {
          showToast(`「${gm.display_name}」请为已勾选的评论分组填写大于 0 的数量`, "warning");
          return;
        }
        const allocList = rawEntries
          .map(([gid, cnt]) => ({ group_id: Number(gid), count: Number(cnt) }))
          .filter((a) => a.count > 0);
        const totalAlloc = allocList.reduce((s, a) => s + a.count, 0);
        if (totalAlloc > 200) {
          showToast(`「${gm.display_name}」单次抽评总条数不能超过 200 条`, "warning");
          return;
        }
        const qtyErr = validateModeOrderCount(gm, totalAlloc);
        if (qtyErr) {
          showToast(`「${gm.display_name}」${qtyErr}`, "warning");
          return;
        }
        modesPayload.push({
          yunyeka_goods_id: gm.goods_id,
          packaging_kind: gm.packaging_kind,
          group_allocations: allocList,
        });
      } else {
        const qtyErr = validateModeOrderCount(gm, cfg.orderNum);
        if (qtyErr) {
          showToast(`「${gm.display_name}」${qtyErr}`, "warning");
          return;
        }
        modesPayload.push({
          yunyeka_goods_id: gm.goods_id,
          packaging_kind: gm.packaging_kind,
          order_num: Number(cfg.orderNum),
        });
      }
    }

    if (
      dateMode === "recent_days" &&
      (typeof recentDays !== "number" || recentDays < 1 || recentDays > 30)
    ) {
      showToast("最近天数需在 1~30 之间", "warning");
      return;
    }
    if (dateMode === "fixed_range") {
      if (!fixedStartDate || !fixedEndDate) {
        showToast("固定日期模式请填写起止日期", "warning");
        return;
      }
      const sd = new Date(`${fixedStartDate}T00:00:00`);
      const ed = new Date(`${fixedEndDate}T00:00:00`);
      if (Number.isNaN(sd.getTime()) || Number.isNaN(ed.getTime())) {
        showToast("日期格式无效", "warning");
        return;
      }
      if (sd > ed) {
        showToast("开始日期不能晚于结束日期", "warning");
        return;
      }
      const diffDays = Math.round((ed.getTime() - sd.getTime()) / 86400000);
      if (diffDays > 31) {
        showToast("固定起止日期范围跨度不能超过 31 天", "warning");
        return;
      }
    }
    if (typeof intervalMinutes !== "number" || intervalMinutes < 30 || intervalMinutes > 1440) {
      showToast("扫描间隔需在 30~1440 分钟之间", "warning");
      return;
    }

    const parsedMetricFilters: MetricFilters = {};
    for (const key of ALL_METRIC_KEYS) {
      const rawRange = metricInputs[key];
      const minStr = rawRange.min.trim();
      const maxStr = rawRange.max.trim();
      let minVal: number | null = null;
      let maxVal: number | null = null;
      if (minStr !== "") {
        minVal = Number(minStr);
        if (!Number.isFinite(minVal) || minVal < 0) {
          showToast(`「${METRIC_LABEL_MAP[key].label}」最小值必须为大于等于 0 的数字`, "warning");
          return;
        }
      }
      if (maxStr !== "") {
        maxVal = Number(maxStr);
        if (!Number.isFinite(maxVal) || maxVal < 0) {
          showToast(`「${METRIC_LABEL_MAP[key].label}」最大值必须为大于等于 0 的数字`, "warning");
          return;
        }
      }
      if (minVal !== null && maxVal !== null && minVal > maxVal) {
        showToast(`「${METRIC_LABEL_MAP[key].label}」最小值不能大于最大值`, "warning");
        return;
      }
      if (minVal !== null || maxVal !== null) {
        parsedMetricFilters[key] = {
          ...(minVal !== null ? { min: minVal } : {}),
          ...(maxVal !== null ? { max: maxVal } : {}),
        };
      }
    }

    const payload: AutoPackagingRuleUpsertPayload = {
      name: name.trim(),
      brand_id: Number(brandId),
      spu_id: Number(spuId),
      oauth_account_ids: selectedAccountIds,
      include_keywords: parseKeywordsInput(includeText),
      exclude_keywords: parseKeywordsInput(excludeText),
      date_mode: dateMode,
      recent_days: typeof recentDays === "number" ? recentDays : 7,
      fixed_start_date: dateMode === "fixed_range" ? fixedStartDate : null,
      fixed_end_date: dateMode === "fixed_range" ? fixedEndDate : null,
      metric_date_mode: metricDateMode,
      metric_filters: parsedMetricFilters,
      metric_sort_by: metricSortBy,
      modes_config: modesPayload,
      auto_reply_enabled: autoReplyEnabled,
      interval_minutes: intervalMinutes,
    };

    setSavingRule(true);
    try {
      if (editingRule) {
        await api.put(`/api/v1/automation/rules/${editingRule.id}`, payload);
        showToast("自动化规则已更新", "success");
      } else {
        await api.post("/api/v1/automation/rules", payload);
        showToast("自动化规则已创建（默认关闭，建议先试运行预览）", "success");
      }
      setEditorOpen(false);
      await loadRules();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存自动化规则失败", "error");
    } finally {
      setSavingRule(false);
    }
  };

  const handleToggleRule = async (rule: AutoPackagingRule) => {
    const nextEnabled = !rule.enabled;
    if (nextEnabled) {
      const ok = await confirm({
        title: `确认开启自动化规则「${rule.name}」？`,
        message: `开启后将每 ${rule.interval_minutes} 分钟自动扫描磁力金牛视频库，并对命中素材自动排队下单，请确认开启`,
        confirmText: "确认开启",
      });
      if (!ok) return;
    }
    setBusyRuleId(rule.id);
    try {
      await api.patch(`/api/v1/automation/rules/${rule.id}/toggle`, { enabled: nextEnabled });
      showToast(nextEnabled ? "规则已开启自动执行" : "规则已暂停", "success");
      await loadRules();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "切换规则状态失败", "error");
    } finally {
      setBusyRuleId(null);
    }
  };

  const handleDryRun = async (rule: AutoPackagingRule) => {
    setBusyRuleId(rule.id);
    setBusyAction({ ruleId: rule.id, ruleName: rule.name, kind: "dry_run" });
    try {
      const res = await api.post<AutoPackagingDryRunResponse>(
        `/api/v1/automation/rules/${rule.id}/dry-run`
      );
      setDryRunRuleRef(rule);
      setDryRunResult(res);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "试运行预览失败", "error");
    } finally {
      setBusyRuleId(null);
      setBusyAction(null);
    }
  };

  const handleRunNow = async (rule: AutoPackagingRule) => {
    const ok = await confirm({
      title: `立即执行规则「${rule.name}」？`,
      message: "立即扫描磁力金牛视频库并将命中素材加入下单队列，请确认执行",
      confirmText: "立即执行",
    });
    if (!ok) return;
    setBusyRuleId(rule.id);
    setBusyAction({ ruleId: rule.id, ruleName: rule.name, kind: "run_now" });
    try {
      const run = await api.post<AutoPackagingRun>(
        `/api/v1/automation/rules/${rule.id}/run-now`
      );
      showToast(
        `执行完成：扫描 ${run.scanned_count} 条，命中 ${run.matched_count} 条，下单 ${run.ordered_material_count} 条素材（${run.created_order_count} 笔订单）`,
        run.failed_order_count > 0 ? "warning" : "success"
      );
      await loadRules();
      await onOrdersCreated?.();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "立即执行失败", "error");
    } finally {
      setBusyRuleId(null);
      setBusyAction(null);
    }
  };

  const handleOpenRuns = async (rule: AutoPackagingRule) => {
    setRunsModalRule(rule);
    setExpandedRunId(null);
    setRunsLoading(true);
    try {
      const res = await api.get<{ items: AutoPackagingRun[] }>(
        `/api/v1/automation/rules/${rule.id}/runs`,
        { page: 1, page_size: 30 }
      );
      setRunsList(unwrapList<AutoPackagingRun>(res).items);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "加载运行日志失败", "error");
    } finally {
      setRunsLoading(false);
    }
  };

  const handleDeleteRule = async (rule: AutoPackagingRule) => {
    const ok = await confirm({
      title: `删除自动化规则「${rule.name}」？`,
      message: "删除后将停止该规则后续调度（已生成的包装订单不受影响）。",
      confirmText: "确认删除",
      tone: "danger",
    });
    if (!ok) return;
    setBusyRuleId(rule.id);
    try {
      await api.delete(`/api/v1/automation/rules/${rule.id}`);
      showToast("已删除自动化规则", "success");
      await loadRules();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "删除失败", "error");
    } finally {
      setBusyRuleId(null);
    }
  };

  return (
    <div className="space-y-4">
      <GlassCard className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="space-y-1">
          <div className="text-sm font-bold text-[var(--text-main)] flex items-center gap-2">
            <Bot className="w-4 h-4 text-[var(--accent-1)]" />
            自动化包装引擎
          </div>
          <div className="text-xs text-[var(--text-muted)]">
            定时扫描绑定金牛账户的视频库，自动跳过已包装素材，按关键词与创建日期自动入库取短链、组合下单并打标「已包装」；评论订单完成后自动回复预设评论。
          </div>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <PermissionGate perm={PERMS.AUTOMATION_CREATE}>
            <button
              type="button"
              disabled={Boolean(busyAction)}
              onClick={() => void openCreateModal()}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer disabled:opacity-50"
            >
              <Plus className="w-3.5 h-3.5" />
              新建自动化规则
            </button>
          </PermissionGate>
        </div>
      </GlassCard>

      {loading && rules.length === 0 ? (
        <GlassCard className="py-14 text-center text-sm text-[var(--text-muted)]">
          加载自动化规则中...
        </GlassCard>
      ) : rules.length === 0 ? (
        <GlassCard className="py-14 text-center space-y-2">
          <div className="text-sm text-[var(--text-muted)]">尚未配置自动化包装规则</div>
          <div className="text-xs text-[var(--text-muted)]">
            点击右上角「新建自动化规则」，支持先通过「试运行预览」确认命中素材后再开启自动执行。
          </div>
        </GlassCard>
      ) : (
        <div className="relative">
          {busyAction && (
            <div className="absolute inset-0 z-20 rounded-2xl bg-[var(--backdrop-bg)]/55 backdrop-blur-[2px] flex items-center justify-center p-4">
              <div className="px-5 py-3.5 rounded-2xl border border-[var(--border-strong)] bg-[var(--modal-bg)] shadow-xl flex items-center gap-3 max-w-md">
                <Loader2 className="w-5 h-5 text-[var(--accent-1)] animate-spin shrink-0" />
                <div className="space-y-0.5">
                  <div className="text-xs font-bold text-[var(--text-main)]">
                    {busyAction.kind === "dry_run"
                      ? `正在试运行预览 · ${busyAction.ruleName}`
                      : `正在立即执行 · ${busyAction.ruleName}`}
                  </div>
                  <div className="text-[11px] text-[var(--text-muted)]">
                    {busyAction.kind === "dry_run"
                      ? "正在扫描磁力金牛视频库与投放报表，请稍候..."
                      : "正在扫描磁力金牛视频库并写入下单队列，请稍候..."}
                  </div>
                </div>
              </div>
            </div>
          )}
          <div
            className={`grid grid-cols-1 gap-3 transition-opacity ${
              busyAction ? "pointer-events-none select-none opacity-60" : ""
            }`}
          >
          {rules.map((rule) => {
            const isBusy = busyRuleId === rule.id || Boolean(busyAction);
            const accNames = rule.oauth_account_ids
              .map((aid) => oauthAccounts.find((a) => a.id === aid)?.account_name || `账户#${aid}`)
              .join("、");
            return (
              <GlassCard key={rule.id} className="p-4 space-y-3">
                <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
                  <div className="space-y-1.5 min-w-0">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-base font-bold text-[var(--text-main)]">
                        {rule.name}
                      </span>
                      {rule.enabled ? (
                        rule.last_run_status === "paused_balance" ? (
                          <StatusBadge variant="amber">余额不足待续单</StatusBadge>
                        ) : (
                          <StatusBadge variant="emerald">运行中</StatusBadge>
                        )
                      ) : rule.last_run_status === "paused_balance" ? (
                        <StatusBadge variant="rose">余额不足已暂停</StatusBadge>
                      ) : (
                        <StatusBadge variant="slate">已暂停</StatusBadge>
                      )}
                      {(rule.pending_queue_count ?? 0) > 0 && (
                        <span className="text-[11px] px-2 py-0.5 rounded-full border badge-sky font-medium">
                          排队下单中 {rule.pending_queue_count} 笔
                        </span>
                      )}
                      {(rule.paused_queue_count ?? 0) > 0 && (
                        <span className="text-[11px] px-2 py-0.5 rounded-full border badge-rose font-medium">
                          余额不足待续单 {rule.paused_queue_count} 笔
                        </span>
                      )}
                      {rule.brand_name && (
                        <span className="text-[11px] px-2 py-0.5 rounded-full border badge-violet font-medium">
                          {rule.brand_name}
                        </span>
                      )}
                      {rule.spu_name && (
                        <span className="text-[11px] px-2 py-0.5 rounded-full border badge-emerald font-medium">
                          {rule.spu_name}
                        </span>
                      )}
                      <span className="text-[11px] px-2 py-0.5 rounded-full border badge-sky">
                        账户：{accNames || "未绑定"}
                      </span>
                      {rule.auto_reply_enabled && (
                        <span className="text-[11px] px-2 py-0.5 rounded-full border badge-amber">
                          完成后自动回复
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-3 flex-wrap text-xs text-[var(--text-muted)]">
                      <span>
                        关键词：
                        {rule.include_keywords.length > 0
                          ? rule.include_keywords.join(" / ")
                          : "不限（匹配全部未包装素材）"}
                      </span>
                      {rule.exclude_keywords.length > 0 && (
                        <span>排除：{rule.exclude_keywords.join(" / ")}</span>
                      )}
                      <span className="inline-flex items-center gap-1">
                        <Calendar className="w-3.5 h-3.5" />
                        {rule.date_mode === "fixed_range"
                          ? `${rule.fixed_start_date} ~ ${rule.fixed_end_date}`
                          : `近 ${rule.recent_days} 天`}
                      </span>
                      <span>每 {rule.interval_minutes} 分钟扫描</span>
                      {ALL_METRIC_KEYS.map((mk) => {
                        const badgeText = formatMetricRangeBadge(mk, rule.metric_filters?.[mk]);
                        if (!badgeText) return null;
                        return (
                          <span key={`${rule.id}-mf-${mk}`}>
                            {badgeText}
                          </span>
                        );
                      })}
                    </div>

                    <div className="flex items-center gap-1.5 flex-wrap">
                      {(rule.modes_config || []).map((m, idx) => (
                        <span
                          key={`${rule.id}-m-${idx}`}
                          className="text-[11px] px-2 py-0.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-inset)] text-[var(--text-secondary)]"
                        >
                          {m.goods_display_name || getPackagingKindLabel(m.packaging_kind)}
                          {m.group_allocations?.length
                            ? ` (${m.group_allocations.reduce((s, a) => s + a.count, 0)}条)`
                            : m.order_num
                            ? ` (${m.order_num})`
                            : ""}
                        </span>
                      ))}
                      <span className="inline-flex items-baseline gap-1 text-[11px] px-2.5 py-0.5 rounded-lg border border-[var(--badge-emerald-border)] bg-[var(--badge-emerald-bg)] text-[var(--tone-emerald-text)]">
                        <span>今日已下</span>
                        <strong className="text-sm font-extrabold tabular-nums leading-none">
                          {rule.today_ordered_count}
                        </strong>
                        <span>条</span>
                      </span>
                      <span className="inline-flex items-baseline gap-1 text-[11px] px-2.5 py-0.5 rounded-lg border border-[var(--badge-sky-border)] bg-[var(--badge-sky-bg)] text-[var(--tone-sky-text)]">
                        <span>累计已下</span>
                        <strong className="text-sm font-extrabold tabular-nums leading-none">
                          {rule.total_ordered_count ?? 0}
                        </strong>
                        <span>条</span>
                      </span>
                      {rule.metric_sort_by && rule.metric_sort_by !== "cost_desc" && (
                        <span className="text-[11px] px-2 py-0.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-inset)] text-[var(--text-secondary)]">
                          排序：{getMetricSortLabel(rule.metric_sort_by)}
                        </span>
                      )}
                      {rule.last_run_at && (
                        <span className="text-[11px] text-[var(--text-muted)] ml-1">
                          上次执行：{formatDateTime(rule.last_run_at)}
                        </span>
                      )}
                    </div>

                    {rule.last_error && (
                      <div className="text-xs text-[var(--tone-rose-text)] flex items-center gap-1">
                        <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
                        <span>{rule.last_error}</span>
                      </div>
                    )}
                  </div>

                  <div className="flex items-center gap-2 flex-wrap shrink-0">
                    <PermissionGate perm={PERMS.AUTOMATION_UPDATE}>
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleToggleRule(rule)}
                        className={`px-3 py-1.5 rounded-lg text-xs font-semibold border cursor-pointer disabled:opacity-50 ${
                          rule.enabled
                            ? "badge-amber hover:brightness-105"
                            : "badge-emerald hover:brightness-105"
                        }`}
                      >
                        {rule.enabled ? "暂停规则" : "开启自动执行"}
                      </button>
                    </PermissionGate>
                    <PermissionGate perm={PERMS.AUTOMATION_RUN}>
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleDryRun(rule)}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg theme-btn-secondary text-xs cursor-pointer disabled:opacity-50"
                      >
                        {busyAction?.ruleId === rule.id && busyAction.kind === "dry_run" ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--accent-1)]" />
                        ) : (
                          <Sparkles className="w-3.5 h-3.5 text-[var(--accent-1)]" />
                        )}
                        试运行预览
                      </button>
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleRunNow(rule)}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg theme-btn-secondary text-xs cursor-pointer disabled:opacity-50"
                      >
                        {busyAction?.ruleId === rule.id && busyAction.kind === "run_now" ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <Play className="w-3.5 h-3.5" />
                        )}
                        立即执行
                      </button>
                    </PermissionGate>
                    <button
                      type="button"
                      onClick={() => void handleOpenRuns(rule)}
                      className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg theme-btn-secondary text-xs cursor-pointer"
                    >
                      <History className="w-3.5 h-3.5" />
                      日志
                    </button>
                    <PermissionGate perm={PERMS.AUTOMATION_UPDATE}>
                      <button
                        type="button"
                        onClick={() => void openEditModal(rule)}
                        className="p-1.5 rounded-lg theme-btn-secondary cursor-pointer"
                        title="编辑规则"
                      >
                        <Edit3 className="w-3.5 h-3.5" />
                      </button>
                    </PermissionGate>
                    <PermissionGate perm={PERMS.AUTOMATION_DELETE}>
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleDeleteRule(rule)}
                        className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--tone-rose-text)] hover:bg-[var(--badge-rose-bg)] cursor-pointer"
                        title="删除规则"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </PermissionGate>
                  </div>
                </div>
              </GlassCard>
            );
          })}
          </div>
        </div>
      )}

      {/* Create / Edit Rule Modal */}
      <Modal
        open={editorOpen}
        onClose={() => !savingRule && setEditorOpen(false)}
        title={editingRule ? `编辑自动化规则 · ${editingRule.name}` : "新建自动化包装规则"}
        subtitle="新建规则默认关闭，建议先点击「试运行预览」核对命中素材与预估费用后再开启"
        maxWidthClass="max-w-4xl"
      >
        <form onSubmit={handleSaveRule} className="space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">规则名称 *</label>
              <input
                type="text"
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="例如：小蛮腰新素材自动种草+点赞"
                className="w-full px-3 py-2 rounded-xl theme-input text-sm"
              />
            </div>
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">所属品牌 *</label>
              <select
                value={brandId}
                onChange={(e) => {
                  const nextBid = e.target.value;
                  setBrandId(nextBid);
                  setSpuId("");
                  setSelectedAccountIds([]);
                  pruneIncompatibleAllocations(nextBid, "");
                }}
                className="w-full px-3 py-2 rounded-xl theme-select text-sm"
              >
                <option value="">请选择品牌</option>
                {brandTree.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1.5">
              绑定扫描的磁力金牛账户（可多选）*
            </label>
            <div className="flex flex-wrap gap-2">
              {accountsForSelectedBrand.map((acc) => {
                const checked = selectedAccountIds.includes(acc.id);
                return (
                  <button
                    key={acc.id}
                    type="button"
                    onClick={() =>
                      setSelectedAccountIds((prev) =>
                        prev.includes(acc.id) ? prev.filter((x) => x !== acc.id) : [...prev, acc.id]
                      )
                    }
                    className={`px-3 py-1.5 rounded-xl text-xs border transition-colors cursor-pointer ${
                      checked
                        ? "border-[var(--accent-1)] bg-[var(--accent-1)]/15 text-[var(--accent-1)] font-semibold"
                        : "border-[var(--border-subtle)] bg-[var(--surface-inset)] text-[var(--text-secondary)]"
                    }`}
                  >
                    {acc.account_name}
                  </button>
                );
              })}
              {accountsForSelectedBrand.length === 0 && (
                <span className="text-xs text-[var(--text-muted)]">该品牌下暂无金牛账户</span>
              )}
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                素材昵称包含关键词（逗号分隔，任意命中即可，留空不限）
              </label>
              <input
                type="text"
                value={includeText}
                onChange={(e) => setIncludeText(e.target.value)}
                placeholder="例如：小蛮腰, 睫毛打底膏"
                className="w-full px-3 py-2 rounded-xl theme-input text-sm"
              />
            </div>
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                素材昵称排除关键词（逗号分隔，命中即跳过）
              </label>
              <input
                type="text"
                value={excludeText}
                onChange={(e) => setExcludeText(e.target.value)}
                placeholder="例如：测试, 废片"
                className="w-full px-3 py-2 rounded-xl theme-input text-sm"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 items-end">
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">素材创建日期范围</label>
              <select
                value={dateMode}
                onChange={(e) =>
                  setDateMode(e.target.value === "fixed_range" ? "fixed_range" : "recent_days")
                }
                className="w-full px-3 py-2 rounded-xl theme-select text-sm"
              >
                <option value="recent_days">近 N 天内创建</option>
                <option value="fixed_range">固定起止日期</option>
              </select>
            </div>
            {dateMode === "recent_days" ? (
              <div>
                <label className="block text-xs text-[var(--text-muted)] mb-1">最近天数（1~30）</label>
                <input
                  type="number"
                  min={1}
                  max={30}
                  value={recentDays}
                  onChange={(e) => setRecentDays(parseEditableInt(e.target.value))}
                  className="w-full px-3 py-2 rounded-xl theme-input text-sm"
                />
              </div>
            ) : (
              <div className="sm:col-span-2">
                <label className="block text-xs text-[var(--text-muted)] mb-1">
                  固定起止日期（跨度限 31 天内）
                </label>
                <DateRangePicker
                  startDate={fixedStartDate}
                  endDate={fixedEndDate}
                  maxDays={31}
                  placeholder="点击选择开始与结束日期"
                  onChange={(s, e) => {
                    setFixedStartDate(s);
                    setFixedEndDate(e);
                  }}
                />
              </div>
            )}
          </div>

          {/* Exposed Cost Filter + Metric Window */}
          <div className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] space-y-3">
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 items-end">
              <div>
                <label className="block text-xs text-[var(--text-muted)] mb-1">
                  指标统计周期（标准推广+全站推广）
                </label>
                <select
                  value={metricDateMode}
                  onChange={(e) => setMetricDateMode(e.target.value as MetricDateMode)}
                  className="w-full px-3 py-2 rounded-xl theme-select text-sm"
                >
                  {METRIC_DATE_MODE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block text-xs text-[var(--text-muted)] mb-1">
                  素材消耗下限 (¥，留空不限)
                </label>
                <input
                  type="number"
                  min={0}
                  step="0.01"
                  value={metricInputs.cost_total.min}
                  onChange={(e) => updateMetricInput("cost_total", "min", e.target.value)}
                  placeholder="最小消耗，如 500"
                  className="w-full px-3 py-2 rounded-xl theme-input text-sm"
                />
              </div>
              <div>
                <label className="block text-xs text-[var(--text-muted)] mb-1">
                  素材消耗上限 (¥，留空不限)
                </label>
                <input
                  type="number"
                  min={0}
                  step="0.01"
                  value={metricInputs.cost_total.max}
                  onChange={(e) => updateMetricInput("cost_total", "max", e.target.value)}
                  placeholder="最大消耗，留空不限"
                  className="w-full px-3 py-2 rounded-xl theme-input text-sm"
                />
              </div>
            </div>

            {/* Collapsible Advanced Metrics */}
            <div className="border-t border-[var(--border-subtle)] pt-2.5">
              <div className="flex items-center justify-between gap-2">
                <button
                  type="button"
                  onClick={() => setAdvancedMetricsOpen((prev) => !prev)}
                  className="inline-flex items-center gap-2 text-xs font-semibold text-[var(--text-main)] hover:text-[var(--accent-1)] cursor-pointer"
                >
                  <SlidersHorizontal className="w-3.5 h-3.5 text-[var(--accent-1)]" />
                  <span>更多指标筛选与排序</span>
                  <span
                    className={`px-2 py-0.5 rounded-full text-[11px] border ${
                      activeAdvancedFilterCount > 0
                        ? "border-[var(--accent-1)]/40 bg-[var(--accent-1)]/15 text-[var(--accent-1)]"
                        : "border-[var(--border-subtle)] bg-[var(--surface)] text-[var(--text-muted)]"
                    }`}
                  >
                    {activeAdvancedFilterCount > 0
                      ? `已设 ${activeAdvancedFilterCount} 项`
                      : "默认不限"}
                  </span>
                  {advancedMetricsOpen ? (
                    <ChevronUp className="w-3.5 h-3.5" />
                  ) : (
                    <ChevronDown className="w-3.5 h-3.5" />
                  )}
                </button>
                {advancedMetricsOpen && activeAdvancedFilterCount > 0 && (
                  <button
                    type="button"
                    onClick={clearAdvancedMetrics}
                    className="text-[11px] text-[var(--text-muted)] hover:text-[var(--tone-rose-text)] cursor-pointer"
                  >
                    清空折叠指标
                  </button>
                )}
              </div>

              {advancedMetricsOpen && (
                <div className="mt-3 space-y-3">
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    {ADVANCED_METRIC_DEFS.map((def) => {
                      const inp = metricInputs[def.key];
                      return (
                        <div
                          key={def.key}
                          className="p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] space-y-1.5"
                        >
                          <div className="text-xs font-medium text-[var(--text-main)]">
                            {def.label}
                            {def.unit ? ` (${def.unit})` : ""}
                          </div>
                          <div className="flex items-center gap-2">
                            <input
                              type="number"
                              min={0}
                              step={def.step}
                              value={inp.min}
                              onChange={(e) => updateMetricInput(def.key, "min", e.target.value)}
                              placeholder={def.minPlaceholder}
                              className="w-full px-2.5 py-1.5 rounded-lg theme-input text-xs"
                            />
                            <span className="text-xs text-[var(--text-muted)]">~</span>
                            <input
                              type="number"
                              min={0}
                              step={def.step}
                              value={inp.max}
                              onChange={(e) => updateMetricInput(def.key, "max", e.target.value)}
                              placeholder={def.maxPlaceholder}
                              className="w-full px-2.5 py-1.5 rounded-lg theme-input text-xs"
                            />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                  <div className="flex flex-col sm:flex-row sm:items-center gap-2">
                    <label
                      className="text-xs text-[var(--text-muted)] shrink-0"
                      title="命中素材将按此顺序依次排队下单，余额快耗尽时优先保障排在前面的素材"
                    >
                      下单优先顺序：
                    </label>
                    <select
                      value={metricSortBy}
                      onChange={(e) => setMetricSortBy(e.target.value as MetricSortBy)}
                      className="sm:w-64 px-3 py-1.5 rounded-xl theme-select text-xs"
                    >
                      {METRIC_SORT_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                    <span className="text-[11px] text-[var(--text-muted)]">
                      命中素材按此顺序排队依次下单，每笔随机间隔 5~10 秒
                    </span>
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* Packaging Modes */}
          <div className="space-y-2.5">
            <label className="block text-xs font-semibold text-[var(--text-muted)]">
              包装方式与数量 *
            </label>
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                归属商品 *
              </label>
              <select
                value={spuId}
                disabled={!brandId}
                onChange={(e) => {
                  const nextSid = e.target.value;
                  setSpuId(nextSid);
                  pruneIncompatibleAllocations(brandId, nextSid);
                }}
                className="w-full sm:w-72 px-3 py-2 rounded-xl theme-select text-sm disabled:opacity-50"
              >
                <option value="">
                  {!brandId
                    ? "请先选择所属品牌"
                    : spusForSelectedBrand.length === 0
                    ? "该品牌下暂无商品，请先在品牌管理维护"
                    : "请选择归属商品"}
                </option>
                {spusForSelectedBrand.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </select>
            </div>

            {!spuId ? (
              <div className="rounded-xl border border-dashed border-[var(--border-subtle)] bg-[var(--surface-inset)] py-5 px-4 text-center text-xs text-[var(--text-muted)]">
                请先选择归属商品，选择后将展示可选包装方式及对应商品的评论分组
              </div>
            ) : (
              <>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {selectableMappings.map((gm) => {
                    const key = `goods:${gm.goods_id}`;
                    const checked = selectedModeKeys.includes(key);
                    return (
                      <label
                        key={key}
                        className={`flex items-center justify-between gap-2 p-2.5 rounded-xl border text-xs cursor-pointer ${
                          checked
                            ? "border-[var(--accent-1)] bg-[var(--accent-1)]/5"
                            : "border-[var(--border-subtle)] bg-[var(--surface-inset)]"
                        }`}
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleModeKey(key, gm)}
                            className="w-4 h-4 accent-[var(--accent-1)]"
                          />
                          <span className="font-semibold text-[var(--text-main)] truncate">
                            {gm.display_name || gm.goods_name}
                          </span>
                        </div>
                        <span className="text-[11px] text-[var(--text-muted)] shrink-0">
                          ¥{gm.goods_price} · {getPackagingKindLabel(gm.packaging_kind)}
                        </span>
                      </label>
                    );
                  })}
                </div>

                {selectedModeKeys.map((key) => {
                  const gm = selectableMappings.find((m) => `goods:${m.goods_id}` === key);
                  if (!gm) return null;
                  const cfg = modeConfigs[key] || { orderNum: gm.goods_min_num || 1, allocations: {} };
                  const allocEntries = Object.entries(cfg.allocations);
                  const totalAlloc = allocEntries.reduce(
                    (s, [, c]) => s + (typeof c === "number" ? c : 0),
                    0
                  );
                  const hasEmptyAlloc = allocEntries.some(
                    ([, c]) => typeof c !== "number" || !Number.isFinite(c) || c < 1
                  );
                  const modeErr = gm.requires_comments
                    ? allocEntries.length === 0
                      ? "请至少勾选一个评论分组并设置抽评数量"
                      : hasEmptyAlloc
                      ? "请为已勾选的评论分组填写大于 0 的数量"
                      : totalAlloc > 200
                      ? "单次抽评总条数不能超过 200 条"
                      : validateModeOrderCount(gm, totalAlloc)
                    : validateModeOrderCount(gm, cfg.orderNum);

                  return (
                    <div
                      key={`cfg-${key}`}
                      className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] space-y-2"
                    >
                      <div className="flex items-center justify-between gap-2 flex-wrap">
                        <div className="text-xs font-bold text-[var(--text-main)]">
                          {gm.display_name || gm.goods_name}
                        </div>
                        <div className="text-[11px] text-[var(--text-muted)] flex items-center gap-2">
                          <span>
                            限制：{gm.goods_min_num}~{gm.goods_max_num} 条
                            {(gm.goods_beishu || 0) > 1 ? ` · ${gm.goods_beishu}的倍数` : ""}
                          </span>
                          {gm.requires_comments && (
                            <span>
                              · 计划总条数：
                              <strong className="text-[var(--text-main)] ml-0.5">{totalAlloc}</strong> 条
                            </span>
                          )}
                        </div>
                      </div>
                      {gm.requires_comments ? (
                        compatibleCrudeGroups.length === 0 ? (
                          <div className="rounded-xl border border-dashed border-[var(--border-subtle)] py-4 text-center text-xs text-[var(--text-muted)]">
                            暂无兼容的文评分组，请先前往「包装内容库」为该商品或品牌创建分组
                          </div>
                        ) : (
                          <div className="max-h-40 overflow-y-auto space-y-1.5">
                            {compatibleCrudeGroups.map(({ group: g, priority }) => {
                              const isChecked = g.id in cfg.allocations;
                              const cnt = cfg.allocations[g.id] ?? "";
                              const commentInputMax = Math.min(200, gm.goods_max_num || 200);
                              const scopeLabel =
                                g.spu_name || (g.brand_id == null ? "全品牌通用" : "品牌通用");
                              return (
                                <div
                                  key={g.id}
                                  className="flex items-center justify-between gap-2 px-2 py-1 rounded-lg bg-[var(--surface)] text-xs"
                                >
                                  <label className="flex items-center gap-2 cursor-pointer min-w-0 flex-1">
                                    <input
                                      type="checkbox"
                                      checked={isChecked}
                                      onChange={() => toggleRuleGroup(key, gm, g.id)}
                                      className="w-3.5 h-3.5 accent-[var(--accent-1)] shrink-0"
                                    />
                                    <span className="truncate">{g.name}</span>
                                    <span className="text-[10px] px-1.5 py-0.5 rounded border badge-slate shrink-0">
                                      {scopeLabel}
                                    </span>
                                    {priority === 1 && (
                                      <span className="text-[10px] px-1.5 py-0.5 rounded border badge-emerald shrink-0">
                                        ★ 本商品
                                      </span>
                                    )}
                                    <span className="text-[10px] text-[var(--text-muted)] shrink-0">
                                      (可用 {g.active_item_count ?? g.item_count ?? 0})
                                    </span>
                                  </label>
                                  {isChecked && (
                                    <input
                                      type="number"
                                      min={1}
                                      max={commentInputMax}
                                      value={cnt}
                                      onChange={(e) =>
                                        setModeConfigs((prev) => ({
                                          ...prev,
                                          [key]: {
                                            ...cfg,
                                            allocations: {
                                              ...cfg.allocations,
                                              [g.id]: parseEditableInt(e.target.value),
                                            },
                                          },
                                        }))
                                      }
                                      className="w-16 px-2 py-0.5 text-center rounded theme-input text-xs shrink-0"
                                    />
                                  )}
                                </div>
                              );
                            })}
                          </div>
                        )
                      ) : (
                        <div className="flex items-center gap-2 text-xs">
                          <span className="text-[var(--text-muted)]">下单数量：</span>
                          <input
                            type="number"
                            min={gm.goods_min_num || 1}
                            max={gm.goods_max_num || 100000}
                            value={cfg.orderNum}
                            onChange={(e) =>
                              setModeConfigs((prev) => ({
                                ...prev,
                                [key]: {
                                  ...cfg,
                                  orderNum: parseEditableInt(e.target.value),
                                },
                              }))
                            }
                            className="w-24 px-2.5 py-1 rounded-lg theme-input text-xs"
                          />
                        </div>
                      )}
                      {modeErr && (
                        <div className="text-[11px] text-[var(--tone-rose-text)]">{modeErr}</div>
                      )}
                    </div>
                  );
                })}
              </>
            )}
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 items-center">
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                扫描间隔(分钟，30~1440)
              </label>
              <input
                type="number"
                min={30}
                max={1440}
                value={intervalMinutes}
                onChange={(e) => setIntervalMinutes(parseEditableInt(e.target.value))}
                className="w-full px-3 py-2 rounded-xl theme-input text-sm"
              />
            </div>
            <div className="pt-4">
              <label className="flex items-center gap-2 text-xs text-[var(--text-main)] cursor-pointer">
                <input
                  type="checkbox"
                  checked={autoReplyEnabled}
                  onChange={(e) => setAutoReplyEnabled(e.target.checked)}
                  className="w-4 h-4 accent-[var(--accent-1)]"
                />
                评论订单完成后自动回复预设回复评论
              </label>
            </div>
          </div>

          <div className="flex justify-end gap-2 pt-3 border-t border-[var(--border-subtle)]">
            <button
              type="button"
              onClick={() => setEditorOpen(false)}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={savingRule}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-50 cursor-pointer"
            >
              {savingRule ? "保存中..." : "保存规则"}
            </button>
          </div>
        </form>
      </Modal>

      {/* Dry Run Preview Modal */}
      <Modal
        open={Boolean(dryRunResult)}
        onClose={() => {
          setDryRunResult(null);
          setDryRunRuleRef(null);
        }}
        title={`试运行预览 · ${dryRunRuleRef?.name || ""}`}
        subtitle="本次仅扫描匹配，不会入库或扣费下单"
        maxWidthClass="max-w-5xl"
      >
        {dryRunResult && (
          <div className="space-y-4">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-xs">
              <div className="p-3 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
                <div className="text-[var(--text-muted)]">扫描素材总数</div>
                <div className="text-lg font-bold text-[var(--text-main)] mt-0.5">
                  {dryRunResult.scanned_count}
                </div>
              </div>
              <div className="p-3 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
                <div className="text-[var(--text-muted)]">跳过已包装/已打标</div>
                <div className="text-lg font-bold text-[var(--text-secondary)] mt-0.5">
                  {dryRunResult.skipped_packaged_count}
                </div>
              </div>
              <div className="p-3 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
                <div className="text-[var(--text-muted)]">本次命中待包装</div>
                <div className="text-lg font-bold text-[var(--accent-1)] mt-0.5">
                  {dryRunResult.matched_count}
                </div>
              </div>
              <div className="p-3 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
                <div className="text-[var(--text-muted)]">预估总费用 / 余额</div>
                <div className="text-sm font-bold text-[var(--text-main)] mt-1">
                  ¥{Number(dryRunResult.total_estimated_cost).toFixed(2)} /{" "}
                  {formatBalance(dryRunResult.current_balance ?? yunyekaInfo?.userBalance)}
                </div>
              </div>
            </div>

            <div className="flex items-center justify-between gap-2 text-xs text-[var(--text-muted)] flex-wrap">
              <span>
                指标统计周期：{getMetricDateModeLabel(dryRunResult.metric_date_mode)}
                {dryRunResult.metric_start_date && dryRunResult.metric_end_date
                  ? `（${dryRunResult.metric_start_date} ~ ${dryRunResult.metric_end_date}）`
                  : ""}
              </span>
              <span>标准推广 + 全站推广</span>
            </div>

            {dryRunResult.warnings && dryRunResult.warnings.length > 0 && (
              <div className="p-3 rounded-xl border border-amber-500/40 bg-amber-500/10 text-xs text-[var(--tone-amber-text)]">
                提示：{dryRunResult.warnings.join("；")}
              </div>
            )}

            {dryRunResult.errors.length > 0 && (
              <div className="p-3 rounded-xl border border-rose-500/40 bg-rose-500/10 text-xs text-[var(--tone-rose-text)]">
                {dryRunResult.errors.join("；")}
              </div>
            )}

            <div className="max-h-72 overflow-auto rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)]">
              {dryRunResult.items.length === 0 ? (
                <div className="py-8 text-center text-xs text-[var(--text-muted)]">
                  当前条件暂未命中待包装素材
                </div>
              ) : (
                <table className="w-full text-left text-xs">
                  <thead className="sticky top-0 z-10 bg-[var(--modal-bg)] border-b border-[var(--border-subtle)] text-[var(--text-muted)] shadow-sm">
                    <tr>
                      <th className="py-2 px-3 font-semibold">素材</th>
                      <th className="py-2 px-2.5 font-semibold text-right whitespace-nowrap">消耗</th>
                      <th className="py-2 px-2.5 font-semibold text-right whitespace-nowrap">GMV</th>
                      <th className="py-2 px-2.5 font-semibold text-right whitespace-nowrap">ROI</th>
                      <th className="py-2 px-2.5 font-semibold text-right whitespace-nowrap">订单</th>
                      <th className="py-2 px-2.5 font-semibold text-right whitespace-nowrap">曝光 / CTR</th>
                      <th className="py-2 px-2.5 font-semibold text-right whitespace-nowrap">3s完播率</th>
                      <th className="py-2 px-2.5 font-semibold text-right whitespace-nowrap">5s完播率</th>
                      <th className="py-2 px-2.5 font-semibold text-right whitespace-nowrap">完播率</th>
                      <th className="py-2 px-3 font-semibold text-right whitespace-nowrap">预估费</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--border-subtle)]">
                    {dryRunResult.items.map((it) => {
                      const ms = it.metrics;
                      return (
                        <tr key={it.photo_id}>
                          <td className="py-2 px-3 max-w-[220px]">
                            <div className="font-mono text-[var(--accent-1)] truncate">
                              {it.photo_id}
                            </div>
                            <div className="text-[var(--text-main)] truncate">
                              {it.photo_name || "未命名素材"}
                            </div>
                          </td>
                          <td className="py-2 px-2.5 text-right tabular-nums whitespace-nowrap font-semibold text-[var(--text-main)]">
                            ¥{Number(ms?.cost_total ?? 0).toFixed(2)}
                          </td>
                          <td className="py-2 px-2.5 text-right tabular-nums whitespace-nowrap text-[var(--text-main)]">
                            ¥{Number(ms?.gmv ?? 0).toFixed(2)}
                          </td>
                          <td className="py-2 px-2.5 text-right tabular-nums whitespace-nowrap text-[var(--text-main)]">
                            {Number(ms?.roi ?? 0).toFixed(2)}
                          </td>
                          <td className="py-2 px-2.5 text-right tabular-nums whitespace-nowrap text-[var(--text-secondary)]">
                            {ms?.order_count ?? 0}
                          </td>
                          <td className="py-2 px-2.5 text-right tabular-nums whitespace-nowrap text-[var(--text-muted)]">
                            {ms?.impressions ?? 0} / {Number(ms?.ctr ?? 0).toFixed(2)}%
                          </td>
                          <td className="py-2 px-2.5 text-right tabular-nums whitespace-nowrap text-[var(--text-secondary)]">
                            {Number(ms?.play_3s_rate ?? 0).toFixed(2)}%
                          </td>
                          <td className="py-2 px-2.5 text-right tabular-nums whitespace-nowrap text-[var(--text-secondary)]">
                            {Number(ms?.play_5s_rate ?? 0).toFixed(2)}%
                          </td>
                          <td className="py-2 px-2.5 text-right tabular-nums whitespace-nowrap text-[var(--text-secondary)]">
                            {Number(ms?.play_end_rate ?? 0).toFixed(2)}%
                          </td>
                          <td className="py-2 px-3 text-right tabular-nums whitespace-nowrap text-[var(--text-muted)]">
                            ¥{Number(dryRunResult.estimated_cost_per_material).toFixed(2)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        )}
      </Modal>

      {/* Run History Modal */}
      <Modal
        open={Boolean(runsModalRule)}
        onClose={() => setRunsModalRule(null)}
        title={`执行日志 · ${runsModalRule?.name || ""}`}
        maxWidthClass="max-w-3xl"
      >
        {runsLoading ? (
          <div className="py-10 text-center text-xs text-[var(--text-muted)]">加载日志中...</div>
        ) : runsList.length === 0 ? (
          <div className="py-10 text-center text-xs text-[var(--text-muted)]">暂无执行记录</div>
        ) : (
          <div className="max-h-[65vh] overflow-y-auto space-y-2.5 pr-1">
            {runsList.map((r) => {
              const isExpanded = expandedRunId === r.id;
              const details = Array.isArray(r.details) ? r.details : [];
              return (
                <div
                  key={r.id}
                  className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] text-xs space-y-1.5"
                >
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-[var(--text-muted)]">#{r.id}</span>
                      {(() => {
                        const meta = getRunStatusBadgeMeta(r);
                        return <StatusBadge variant={meta.variant}>{meta.label}</StatusBadge>;
                      })()}
                      <span className="text-[var(--text-muted)]">
                        {formatDateTime(r.started_at)}
                      </span>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="text-[var(--text-secondary)]">
                        扫描 {r.scanned_count} · 命中 {r.matched_count} · 下单 {r.ordered_material_count} 素材（{r.created_order_count} 单 / 失败 {r.failed_order_count}）
                      </span>
                      {details.length > 0 && (
                        <button
                          type="button"
                          onClick={() => setExpandedRunId(isExpanded ? null : r.id)}
                          className="text-[11px] text-[var(--accent-1)] hover:underline cursor-pointer"
                        >
                          {isExpanded ? "收起明细" : `明细 (${details.length})`}
                        </button>
                      )}
                    </div>
                  </div>
                  {r.error_message && (
                    <div className="text-[var(--tone-rose-text)]">{r.error_message}</div>
                  )}
                  {isExpanded && details.length > 0 && (
                    <div className="mt-2 pt-2 border-t border-[var(--border-subtle)] space-y-1.5 max-h-72 overflow-y-auto">
                      {details.map((d, idx) => {
                        const ms = (d.metrics || null) as MaterialMetricsSnapshot | null;
                        const orders = Array.isArray(d.orders)
                          ? (d.orders as Array<{
                              queue_id?: number;
                              packaging_order_id?: number | null;
                              goods_id?: number;
                              goods_name?: string | null;
                              packaging_kind?: string | null;
                              qty?: number;
                              status?: string;
                              error?: string | null;
                            }>)
                          : [];
                        const createdCnt = Number(d.created_orders ?? 0);
                        const failedCnt = Number(
                          d.failed_orders ??
                            (Array.isArray(d.errors) ? d.errors.length : d.error ? 1 : 0)
                        );
                        const pendingCnt = Number(d.pending_orders ?? 0);
                        const pausedCnt = Number(d.paused_orders ?? 0);
                        const legacyErrors = Array.isArray(d.errors)
                          ? (d.errors as string[])
                          : d.error
                          ? [String(d.error)]
                          : [];

                        return (
                          <div
                            key={`${r.id}-d-${idx}`}
                            className="p-2 rounded-lg bg-[var(--surface)] border border-[var(--border-subtle)]/60 text-[11px] space-y-1"
                          >
                            <div className="flex items-center justify-between gap-2 flex-wrap">
                              <div className="flex items-center gap-1 min-w-0 flex-1">
                                <span className="font-mono text-[var(--accent-1)] shrink-0">
                                  {String(d.photo_id || "")}
                                </span>
                                {Boolean(d.photo_id) && (
                                  <button
                                    type="button"
                                    onClick={() => {
                                      void navigator.clipboard.writeText(String(d.photo_id));
                                      showToast("素材ID已复制", "info");
                                    }}
                                    className="inline-flex items-center text-[var(--text-muted)] hover:text-[var(--accent-1)] mr-1 cursor-pointer shrink-0"
                                    title="复制素材ID"
                                  >
                                    <Copy className="w-3 h-3" />
                                  </button>
                                )}
                                <span className="text-[var(--text-main)] truncate">
                                  {String(d.photo_name || "")}
                                </span>
                              </div>
                              <div className="shrink-0 flex items-center gap-2 tabular-nums">
                                {r.trigger_type !== "dry_run" &&
                                  (d.status === "skipped_unavailable" ? (
                                    <span className="px-1.5 py-0.5 rounded border text-[10px] font-medium badge-amber">
                                      已屏蔽自动跳过
                                    </span>
                                  ) : (
                                    <span className="flex items-center gap-1.5">
                                      <span
                                        className={
                                          createdCnt > 0
                                            ? "text-[var(--tone-emerald-text)] font-medium"
                                            : "text-[var(--text-muted)]"
                                        }
                                      >
                                        成功 {createdCnt} 单
                                      </span>
                                      <span
                                        className={
                                          failedCnt > 0
                                            ? "text-[var(--tone-rose-text)] font-medium"
                                            : "text-[var(--text-muted)]"
                                        }
                                      >
                                        失败 {failedCnt} 单
                                      </span>
                                      {pendingCnt > 0 && (
                                        <span className="text-[var(--tone-amber-text)]">
                                          排队 {pendingCnt}
                                        </span>
                                      )}
                                      {pausedCnt > 0 && (
                                        <span className="text-[var(--tone-rose-text)]">
                                          暂停 {pausedCnt}
                                        </span>
                                      )}
                                    </span>
                                  ))}
                              </div>
                            </div>

                            {ms && (
                              <div className="text-[var(--text-muted)] tabular-nums">
                                消耗 ¥{Number(ms.cost_total ?? 0).toFixed(2)} · GMV ¥
                                {Number(ms.gmv ?? 0).toFixed(2)} · ROI{" "}
                                {Number(ms.roi ?? 0).toFixed(2)} · 3s完播{" "}
                                {Number(ms.play_3s_rate ?? 0).toFixed(1)}%
                              </div>
                            )}

                            {orders.length > 0 ? (
                              <div className="pt-1 border-t border-[var(--border-subtle)]/50 space-y-1">
                                {orders.map((ord, oIdx) => {
                                  const st = ord.status || "";
                                  const stBadge =
                                    st === "succeeded"
                                      ? { cls: "badge-emerald", text: "成功" }
                                      : st === "failed"
                                      ? { cls: "badge-rose", text: "失败" }
                                      : st === "paused_balance"
                                      ? { cls: "badge-rose", text: "余额不足暂停" }
                                      : st === "cancelled"
                                      ? { cls: "badge-slate", text: "已取消" }
                                      : { cls: "badge-amber", text: "排队中" };
                                  const modeTitle =
                                    ord.goods_name ||
                                    getPackagingKindLabel(ord.packaging_kind || undefined);
                                  return (
                                    <div
                                      key={`${r.id}-d-${idx}-o-${ord.queue_id ?? oIdx}`}
                                      className="flex items-start gap-1.5 flex-wrap leading-relaxed"
                                    >
                                      <span
                                        className={`px-1.5 py-0 rounded border text-[10px] font-medium shrink-0 ${stBadge.cls}`}
                                      >
                                        {stBadge.text}
                                      </span>
                                      {ord.packaging_order_id != null && (
                                        <span className="font-mono text-[var(--text-muted)] shrink-0">
                                          #{ord.packaging_order_id}
                                        </span>
                                      )}
                                      <span className="font-medium text-[var(--text-main)] shrink-0">
                                        {modeTitle}
                                        {ord.qty ? ` × ${ord.qty}` : ""}
                                      </span>
                                      {ord.error && (
                                        <span className="text-[var(--tone-rose-text)] break-all">
                                          ：{ord.error}
                                        </span>
                                      )}
                                    </div>
                                  );
                                })}
                              </div>
                            ) : d.status === "skipped_unavailable" && d.note ? (
                              <div className="text-[var(--tone-amber-text)] break-all">
                                {String(d.note)}
                              </div>
                            ) : (
                              legacyErrors.length > 0 && (
                                <div className="text-[var(--tone-rose-text)] break-all">
                                  {legacyErrors.join("；")}
                                </div>
                              )
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </Modal>
    </div>
  );
}
