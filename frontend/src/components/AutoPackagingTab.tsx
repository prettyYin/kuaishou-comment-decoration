import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Bot,
  Calendar,
  Edit3,
  History,
  Play,
  Plus,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Trash2,
} from "lucide-react";
import { useConfirm } from "@/components/ConfirmDialog";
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
  FeishuGroup,
  AutoPackagingRule,
  AutoPackagingRuleUpsertPayload,
  AutoPackagingRun,
  BrandTreeItem,
  CommentGroup,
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
}

type EditableNumber = number | "";

interface RuleModeConfigState {
  orderNum: EditableNumber;
  allocations: Record<number, EditableNumber>;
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

export function AutoPackagingTab({
  brandTree,
  oauthAccounts,
  goodsMappings,
  groups,
  yunyekaInfo,
  onRefreshPackagingDeps,
  onOrdersCreated,
}: AutoPackagingTabProps) {
  const { showToast } = useToast();
  const confirm = useConfirm();

  const [rules, setRules] = useState<AutoPackagingRule[]>([]);
  const [feishuGroups, setFeishuGroups] = useState<FeishuGroup[]>([]);
  const [loading, setLoading] = useState(true);

  // Modal states
  const [editorOpen, setEditorOpen] = useState(false);
  const [editingRule, setEditingRule] = useState<AutoPackagingRule | null>(null);
  const [savingRule, setSavingRule] = useState(false);

  // Rule form fields
  const [name, setName] = useState("");
  const [brandId, setBrandId] = useState<string>("");
  const [selectedAccountIds, setSelectedAccountIds] = useState<number[]>([]);
  const [includeText, setIncludeText] = useState("");
  const [excludeText, setExcludeText] = useState("");
  const [dateMode, setDateMode] = useState<"recent_days" | "fixed_range">("recent_days");
  const [recentDays, setRecentDays] = useState<EditableNumber>(7);
  const [fixedStartDate, setFixedStartDate] = useState("");
  const [fixedEndDate, setFixedEndDate] = useState("");
  const [selectedModeKeys, setSelectedModeKeys] = useState<string[]>([]);
  const [modeConfigs, setModeConfigs] = useState<Record<string, RuleModeConfigState>>({});
  const [autoReplyEnabled, setAutoReplyEnabled] = useState(true);
  const [intervalMinutes, setIntervalMinutes] = useState<EditableNumber>(30);
  const [maxPerRun, setMaxPerRun] = useState<EditableNumber>(10);
  const [maxPerDay, setMaxPerDay] = useState<EditableNumber>(50);
  const [minBalanceGuard, setMinBalanceGuard] = useState<EditableNumber>(50);
  const [feishuGroupIds, setFeishuGroupIds] = useState<number[]>([]);

  // Busy & inspection modals
  const [busyRuleId, setBusyRuleId] = useState<number | null>(null);
  const [dryRunResult, setDryRunResult] = useState<AutoPackagingDryRunResponse | null>(null);
  const [dryRunRuleRef, setDryRunRuleRef] = useState<AutoPackagingRule | null>(null);
  const [runsModalRule, setRunsModalRule] = useState<AutoPackagingRule | null>(null);
  const [runsList, setRunsList] = useState<AutoPackagingRun[]>([]);
  const [runsLoading, setRunsLoading] = useState(false);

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
    api
      .get<FeishuGroup[] | { items: FeishuGroup[] }>("/api/v1/feishu/groups")
      .then((res) => setFeishuGroups(unwrapList(res).items || []))
      .catch(() => setFeishuGroups([]));
  }, [loadRules]);

  const accountsForSelectedBrand = useMemo(() => {
    if (!brandId) return oauthAccounts;
    const bid = Number(brandId);
    return oauthAccounts.filter((a) => a.brand_id == null || a.brand_id === bid);
  }, [oauthAccounts, brandId]);

  const crudeGroupsForBrand = useMemo(() => {
    const bid = brandId ? Number(brandId) : null;
    return groups.filter(
      (g) => g.package_type === "crude" && (bid === null || g.brand_id == null || g.brand_id === bid)
    );
  }, [groups, brandId]);

  const selectableMappings = useMemo(
    () => goodsMappings.filter((gm) => gm.packaging_kind !== "image_comment"),
    [goodsMappings]
  );

  const openCreateModal = () => {
    setEditingRule(null);
    const defaultBrand = brandTree[0]?.id ? String(brandTree[0].id) : "";
    setBrandId(defaultBrand);
    setName("");
    setSelectedAccountIds([]);
    setIncludeText("");
    setExcludeText("");
    setDateMode("recent_days");
    setRecentDays(7);
    setFixedStartDate("");
    setFixedEndDate("");
    setSelectedModeKeys([]);
    setModeConfigs({});
    setAutoReplyEnabled(true);
    setIntervalMinutes(30);
    setMaxPerRun(10);
    setMaxPerDay(50);
    setMinBalanceGuard(50);
    setFeishuGroupIds([]);
    setEditorOpen(true);
    void onRefreshPackagingDeps();
  };

  const openEditModal = (rule: AutoPackagingRule) => {
    setEditingRule(rule);
    setName(rule.name);
    setBrandId(rule.brand_id != null ? String(rule.brand_id) : "");
    setSelectedAccountIds(rule.oauth_account_ids || []);
    setIncludeText((rule.include_keywords || []).join(", "));
    setExcludeText((rule.exclude_keywords || []).join(", "));
    setDateMode(rule.date_mode === "fixed_range" ? "fixed_range" : "recent_days");
    setRecentDays(rule.recent_days || 7);
    setFixedStartDate(rule.fixed_start_date || "");
    setFixedEndDate(rule.fixed_end_date || "");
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
    setIntervalMinutes(rule.interval_minutes || 30);
    setMaxPerRun(rule.max_materials_per_run || 10);
    setMaxPerDay(rule.max_materials_per_day || 50);
    setMinBalanceGuard(Number(rule.min_balance_guard ?? 50));
    setFeishuGroupIds(
      rule.feishu_group_ids && rule.feishu_group_ids.length > 0
        ? rule.feishu_group_ids
        : rule.feishu_group_id
          ? [rule.feishu_group_id]
          : []
    );
    setEditorOpen(true);
    void onRefreshPackagingDeps();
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
        nextAlloc[gid] = Math.max(1, gm.goods_min_num || 1);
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
        modesPayload.push({
          yunyeka_goods_id: gm.goods_id,
          packaging_kind: gm.packaging_kind,
          group_allocations: allocList,
        });
      } else {
        if (typeof cfg.orderNum !== "number" || !Number.isFinite(cfg.orderNum) || cfg.orderNum < 1) {
          showToast(`「${gm.display_name}」请输入有效的下单数量`, "warning");
          return;
        }
        modesPayload.push({
          yunyeka_goods_id: gm.goods_id,
          packaging_kind: gm.packaging_kind,
          order_num: cfg.orderNum,
        });
      }
    }

    if (dateMode === "recent_days" && (typeof recentDays !== "number" || recentDays < 1 || recentDays > 90)) {
      showToast("最近天数需在 1~90 之间", "warning");
      return;
    }
    if (typeof intervalMinutes !== "number" || intervalMinutes < 5 || intervalMinutes > 1440) {
      showToast("扫描间隔需在 5~1440 分钟之间", "warning");
      return;
    }
    if (typeof maxPerRun !== "number" || maxPerRun < 1 || maxPerRun > 100) {
      showToast("单轮上限需在 1~100 条之间", "warning");
      return;
    }
    if (typeof maxPerDay !== "number" || maxPerDay < 1 || maxPerDay > 500) {
      showToast("每日上限需在 1~500 条之间", "warning");
      return;
    }
    if (typeof minBalanceGuard !== "number" || minBalanceGuard < 0) {
      showToast("单规则最低余额保护不能小于 0", "warning");
      return;
    }

    const payload: AutoPackagingRuleUpsertPayload = {
      name: name.trim(),
      brand_id: Number(brandId),
      oauth_account_ids: selectedAccountIds,
      include_keywords: parseKeywordsInput(includeText),
      exclude_keywords: parseKeywordsInput(excludeText),
      date_mode: dateMode,
      recent_days: typeof recentDays === "number" ? recentDays : 7,
      fixed_start_date: dateMode === "fixed_range" ? fixedStartDate : null,
      fixed_end_date: dateMode === "fixed_range" ? fixedEndDate : null,
      modes_config: modesPayload,
      auto_reply_enabled: autoReplyEnabled,
      interval_minutes: intervalMinutes,
      max_materials_per_run: maxPerRun,
      max_materials_per_day: maxPerDay,
      min_balance_guard: minBalanceGuard,
      feishu_group_id: feishuGroupIds[0] ?? null,
      feishu_group_ids: feishuGroupIds,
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
        message: `开启后系统将每 ${rule.interval_minutes} 分钟自动扫描金牛视频库并对命中素材真实扣费下单（单轮最多 ${rule.max_materials_per_run} 条，每日最多 ${rule.max_materials_per_day} 条）。`,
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
    }
  };

  const handleRunNow = async (rule: AutoPackagingRule) => {
    const ok = await confirm({
      title: `立即执行规则「${rule.name}」？`,
      message: `将立即扫描金牛视频库并对命中素材真实下单（最多 ${rule.max_materials_per_run} 条），确定继续？`,
      confirmText: "立即执行",
    });
    if (!ok) return;
    setBusyRuleId(rule.id);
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
    }
  };

  const handleOpenRuns = async (rule: AutoPackagingRule) => {
    setRunsModalRule(rule);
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
          <button
            type="button"
            onClick={() => void loadRules()}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl theme-btn-secondary text-xs cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
            刷新
          </button>
          <PermissionGate perm={PERMS.AUTOMATION_CREATE}>
            <button
              type="button"
              onClick={() => void openCreateModal()}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer"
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
        <div className="grid grid-cols-1 gap-3">
          {rules.map((rule) => {
            const isBusy = busyRuleId === rule.id;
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
                        <StatusBadge variant="emerald">运行中</StatusBadge>
                      ) : rule.last_run_status === "paused_balance" ? (
                        <StatusBadge variant="rose">余额不足已暂停</StatusBadge>
                      ) : (
                        <StatusBadge variant="slate">已暂停</StatusBadge>
                      )}
                      {rule.brand_name && (
                        <span className="text-[11px] px-2 py-0.5 rounded-full border badge-violet font-medium">
                          {rule.brand_name}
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
                      <span>
                        今日已下{" "}
                        <strong className="text-[var(--text-main)]">
                          {rule.today_ordered_count}
                        </strong>
                        /{rule.max_materials_per_day} 条 · 单轮上限 {rule.max_materials_per_run} 条
                      </span>
                      <span className="inline-flex items-center gap-1">
                        <ShieldAlert className="w-3.5 h-3.5 text-[var(--tone-amber-text)]" />
                        余额 &lt; ¥{rule.min_balance_guard} 自动暂停
                      </span>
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
                        <Sparkles className="w-3.5 h-3.5 text-[var(--accent-1)]" />
                        试运行预览
                      </button>
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleRunNow(rule)}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg theme-btn-secondary text-xs cursor-pointer disabled:opacity-50"
                      >
                        <Play className="w-3.5 h-3.5" />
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
                  setBrandId(e.target.value);
                  setSelectedAccountIds([]);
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
                <label className="block text-xs text-[var(--text-muted)] mb-1">最近天数（1~90）</label>
                <input
                  type="number"
                  min={1}
                  max={90}
                  value={recentDays}
                  onChange={(e) => setRecentDays(parseEditableInt(e.target.value))}
                  className="w-full px-3 py-2 rounded-xl theme-input text-sm"
                />
              </div>
            ) : (
              <>
                <div>
                  <label className="block text-xs text-[var(--text-muted)] mb-1">开始日期</label>
                  <input
                    type="date"
                    value={fixedStartDate}
                    onChange={(e) => setFixedStartDate(e.target.value)}
                    className="w-full px-3 py-2 rounded-xl theme-input text-sm"
                  />
                </div>
                <div>
                  <label className="block text-xs text-[var(--text-muted)] mb-1">结束日期</label>
                  <input
                    type="date"
                    value={fixedEndDate}
                    onChange={(e) => setFixedEndDate(e.target.value)}
                    className="w-full px-3 py-2 rounded-xl theme-input text-sm"
                  />
                </div>
              </>
            )}
          </div>

          {/* Packaging Modes */}
          <div className="space-y-2.5">
            <label className="block text-xs font-semibold text-[var(--text-muted)]">
              配置自动包装方式与分配比例（可多选组合）*
            </label>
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
              return (
                <div
                  key={`cfg-${key}`}
                  className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] space-y-2"
                >
                  <div className="text-xs font-bold text-[var(--text-main)]">
                    {gm.display_name || gm.goods_name}
                  </div>
                  {gm.requires_comments ? (
                    <div className="max-h-40 overflow-y-auto space-y-1.5">
                      {crudeGroupsForBrand.map((g) => {
                        const isChecked = g.id in cfg.allocations;
                        const cnt = cfg.allocations[g.id] ?? "";
                        return (
                          <div
                            key={g.id}
                            className="flex items-center justify-between gap-2 px-2 py-1 rounded-lg bg-[var(--surface)] text-xs"
                          >
                            <label className="flex items-center gap-2 cursor-pointer">
                              <input
                                type="checkbox"
                                checked={isChecked}
                                onChange={() => toggleRuleGroup(key, gm, g.id)}
                                className="w-3.5 h-3.5 accent-[var(--accent-1)]"
                              />
                              <span>{g.name}</span>
                              <span className="text-[10px] text-[var(--text-muted)]">
                                (可用 {g.active_item_count ?? g.item_count ?? 0})
                              </span>
                            </label>
                            {isChecked && (
                              <input
                                type="number"
                                min={1}
                                max={200}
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
                                className="w-16 px-2 py-0.5 text-center rounded theme-input text-xs"
                              />
                            )}
                          </div>
                        );
                      })}
                    </div>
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
                      <span className="text-[var(--text-muted)]">
                        （范围 {gm.goods_min_num}~{gm.goods_max_num}
                        {(gm.goods_beishu || 0) > 1 ? ` · ${gm.goods_beishu}倍数` : ""}）
                      </span>
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">扫描间隔(分钟)</label>
              <input
                type="number"
                min={5}
                max={1440}
                value={intervalMinutes}
                onChange={(e) => setIntervalMinutes(parseEditableInt(e.target.value))}
                className="w-full px-3 py-2 rounded-xl theme-input text-sm"
              />
            </div>
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">单轮上限(条)</label>
              <input
                type="number"
                min={1}
                max={100}
                value={maxPerRun}
                onChange={(e) => setMaxPerRun(parseEditableInt(e.target.value))}
                className="w-full px-3 py-2 rounded-xl theme-input text-sm"
              />
            </div>
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">每日上限(条)</label>
              <input
                type="number"
                min={1}
                max={500}
                value={maxPerDay}
                onChange={(e) => setMaxPerDay(parseEditableInt(e.target.value))}
                className="w-full px-3 py-2 rounded-xl theme-input text-sm"
              />
            </div>
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">单规则最低余额保护(¥)</label>
              <input
                type="number"
                min={0}
                step="1"
                value={minBalanceGuard}
                onChange={(e) => setMinBalanceGuard(parseEditableInt(e.target.value))}
                className="w-full px-3 py-2 rounded-xl theme-input text-sm"
              />
            </div>
          </div>

          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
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

          <div className="space-y-1.5">
            <label className="block text-xs text-[var(--text-muted)]">
              余额告警飞书通知组（可多选，留空则按「系统与配置」全局设置发送）
            </label>
            <div className="flex flex-wrap gap-1.5">
              {feishuGroups.length === 0 ? (
                <span className="text-xs text-[var(--text-muted)]">暂无飞书通知组</span>
              ) : (
                feishuGroups.map((fg) => {
                  const checked = feishuGroupIds.includes(fg.id);
                  return (
                    <label
                      key={fg.id}
                      className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-xs cursor-pointer transition ${
                        checked
                          ? "border-[var(--accent-1)] bg-[var(--accent-1)]/15 text-[var(--text-main)]"
                          : "border-[var(--border-subtle)] bg-[var(--surface)] text-[var(--text-secondary)]"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() =>
                          setFeishuGroupIds((prev) =>
                            prev.includes(fg.id)
                              ? prev.filter((id) => id !== fg.id)
                              : [...prev, fg.id]
                          )
                        }
                        className="accent-[var(--accent-1)]"
                      />
                      <span>{fg.name}</span>
                    </label>
                  );
                })
              )}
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
        maxWidthClass="max-w-3xl"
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

            {dryRunResult.errors.length > 0 && (
              <div className="p-3 rounded-xl border border-amber-500/40 bg-amber-500/10 text-xs text-[var(--tone-amber-text)]">
                {dryRunResult.errors.join("；")}
              </div>
            )}

            <div className="max-h-64 overflow-y-auto rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] divide-y divide-[var(--border-subtle)]">
              {dryRunResult.items.length === 0 ? (
                <div className="py-8 text-center text-xs text-[var(--text-muted)]">
                  当前条件暂未命中待包装素材
                </div>
              ) : (
                dryRunResult.items.map((it) => (
                  <div
                    key={it.photo_id}
                    className="flex items-center justify-between gap-3 px-3 py-2 text-xs"
                  >
                    <div className="min-w-0 flex items-center gap-2">
                      <span className="font-mono text-[var(--accent-1)] shrink-0">
                        {it.photo_id}
                      </span>
                      <span className="text-[var(--text-main)] truncate">
                        {it.photo_name || "未命名素材"}
                      </span>
                    </div>
                    <span className="text-[11px] text-[var(--text-muted)] shrink-0">
                      ¥{Number(dryRunResult.estimated_cost_per_material).toFixed(2)}
                    </span>
                  </div>
                ))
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
            {runsList.map((r) => (
              <div
                key={r.id}
                className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] text-xs space-y-1.5"
              >
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-[var(--text-muted)]">#{r.id}</span>
                    <StatusBadge
                      variant={
                        r.status === "success"
                          ? "emerald"
                          : r.status === "partial"
                          ? "amber"
                          : "rose"
                      }
                    >
                      {r.trigger_type === "dry_run" ? "试运行" : r.status}
                    </StatusBadge>
                    <span className="text-[var(--text-muted)]">
                      {formatDateTime(r.started_at)}
                    </span>
                  </div>
                  <span className="text-[var(--text-secondary)]">
                    扫描 {r.scanned_count} · 命中 {r.matched_count} · 下单 {r.ordered_material_count} 素材（{r.created_order_count} 单 / 失败 {r.failed_order_count}）
                  </span>
                </div>
                {r.error_message && (
                  <div className="text-[var(--tone-rose-text)]">{r.error_message}</div>
                )}
              </div>
            ))}
          </div>
        )}
      </Modal>
    </div>
  );
}
