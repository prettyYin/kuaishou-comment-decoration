import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Bell, History, Pencil, Plus, Send, Trash2, Webhook } from "lucide-react";
import { useConfirm } from "@/components/ConfirmDialog";
import { GlassCard } from "@/components/GlassCard";
import { Modal } from "@/components/Modal";
import { PasswordInput } from "@/components/PasswordInput";
import { PermissionGate } from "@/components/PermissionGate";
import { StatusBadge } from "@/components/StatusBadge";
import { useToast } from "@/components/Toast";
import { TruncatedText } from "@/components/TruncatedText";
import { api, unwrapList } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDateTime } from "@/lib/format";
import { PERMS } from "@/lib/permissions";
import type { BrandTreeItem, FeishuGroup, FeishuSendLogItem, FeishuWebhook } from "@/types/api";

function getFeishuTestStatusLabel(status?: string | null): string {
  if (status === "success") return "成功";
  if (status === "failed") return "失败";
  return status || "";
}

function getFeishuSendEventLabel(eventType: string): string {
  switch (eventType) {
    case "live_start":
      return "开播提醒";
    case "live_end":
      return "下播提醒";
    case "test":
      return "测试推送";
    default:
      return eventType;
  }
}

interface WebhookFormRow {
  id?: number;
  name: string;
  webhook_url: string;
  secret: string;
  is_active: boolean;
  maskedHint?: string;
}

export function FeishuGroupsPage() {
  const { showToast } = useToast();
  const confirm = useConfirm();
  const { user } = useAuth();
  const isSuperAdmin = Boolean(user?.roles?.includes("super_admin"));

  const [brands, setBrands] = useState<BrandTreeItem[]>([]);
  const [brandFilterId, setBrandFilterId] = useState<number | null>(null);
  const [groups, setGroups] = useState<FeishuGroup[]>([]);
  const [loading, setLoading] = useState(true);
  const [testingId, setTestingId] = useState<number | null>(null);

  // Modal state
  const [modalOpen, setModalOpen] = useState(false);
  const [editingGroup, setEditingGroup] = useState<FeishuGroup | null>(null);
  const [modalBrandId, setModalBrandId] = useState<string>("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [isActive, setIsActive] = useState(true);
  const [webhooks, setWebhooks] = useState<WebhookFormRow[]>([]);
  const [saving, setSaving] = useState(false);

  // Send logs modal state
  const [logsGroup, setLogsGroup] = useState<FeishuGroup | null>(null);
  const [sendLogs, setSendLogs] = useState<FeishuSendLogItem[]>([]);
  const [logsLoading, setLogsLoading] = useState(false);

  const brandMap = useMemo(() => new Map(brands.map((b) => [b.id, b])), [brands]);

  useEffect(() => {
    let active = true;
    api
      .get<BrandTreeItem[] | { items: BrandTreeItem[]; total?: number }>("/api/v1/brands/tree")
      .then((res) => {
        if (!active) return;
        const list = Array.isArray(res) ? res : unwrapList(res).items;
        setBrands(list);
        if (!isSuperAdmin && list.length === 1) {
          setBrandFilterId((prev) => (prev === null ? list[0].id : prev));
        }
      })
      .catch(() => {
        if (active) setBrands([]);
      });
    return () => {
      active = false;
    };
  }, [isSuperAdmin]);

  const loadGroups = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.get<FeishuGroup[] | { items: FeishuGroup[]; total: number }>(
        "/api/v1/feishu/groups",
        brandFilterId !== null ? { brand_id: brandFilterId } : undefined
      );
      setGroups(unwrapList(res).items);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "加载飞书通知组失败", "error");
    } finally {
      setLoading(false);
    }
  }, [brandFilterId, showToast]);

  useEffect(() => {
    void loadGroups();
  }, [loadGroups]);

  const openCreate = () => {
    setEditingGroup(null);
    if (brandFilterId !== null) {
      setModalBrandId(String(brandFilterId));
    } else if (brands.length === 1) {
      setModalBrandId(String(brands[0].id));
    } else {
      setModalBrandId("");
    }
    setName("");
    setDescription("");
    setIsActive(true);
    setWebhooks([{ name: "主群机器人", webhook_url: "", secret: "", is_active: true }]);
    setModalOpen(true);
  };

  const openEdit = (g: FeishuGroup) => {
    setEditingGroup(g);
    setModalBrandId(g.brand_id ? String(g.brand_id) : "");
    setName(g.name);
    setDescription(g.description || "");
    setIsActive(g.is_active);
    setWebhooks(
      g.webhooks.length > 0
        ? g.webhooks.map((w: FeishuWebhook) => ({
            id: w.id,
            name: w.name,
            webhook_url: "",
            secret: "",
            is_active: w.is_active,
            maskedHint: w.webhook_url_masked || "已配置 (留空保持不变)",
          }))
        : [{ name: "群机器人", webhook_url: "", secret: "", is_active: true }]
    );
    setModalOpen(true);
  };

  const addWebhookRow = () => {
    setWebhooks((prev) => [
      ...prev,
      { name: `机器人 ${prev.length + 1}`, webhook_url: "", secret: "", is_active: true },
    ]);
  };

  const removeWebhookRow = (idx: number) => {
    setWebhooks((prev) => prev.filter((_, i) => i !== idx));
  };

  const updateWebhookRow = (idx: number, patch: Partial<WebhookFormRow>) => {
    setWebhooks((prev) => prev.map((row, i) => (i === idx ? { ...row, ...patch } : row)));
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) {
      showToast("请输入通知组名称", "warning");
      return;
    }
    if (!editingGroup && !isSuperAdmin && brands.length > 1 && !modalBrandId) {
      showToast("请选择所属品牌", "warning");
      return;
    }

    const cleanedWebhooks = webhooks
      .filter((w) => w.id || w.webhook_url.trim())
      .map((w) => ({
        id: w.id,
        name: w.name.trim() || "飞书机器人",
        webhook_url: w.webhook_url.trim() || undefined,
        secret: w.secret.trim() || undefined,
        is_active: w.is_active,
      }));

    setSaving(true);
    try {
      if (editingGroup) {
        await api.patch(`/api/v1/feishu/groups/${editingGroup.id}`, {
          name: name.trim(),
          description: description.trim() || null,
          is_active: isActive,
          webhooks: cleanedWebhooks,
        });
        showToast("飞书通知组已更新", "success");
      } else {
        await api.post("/api/v1/feishu/groups", {
          brand_id: modalBrandId ? Number(modalBrandId) : undefined,
          name: name.trim(),
          description: description.trim() || null,
          is_active: isActive,
          webhooks: cleanedWebhooks,
        });
        showToast("飞书通知组已创建", "success");
      }
      setModalOpen(false);
      await loadGroups();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存失败", "error");
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteGroup = async (g: FeishuGroup) => {
    const ok = await confirm({
      title: "删除通知组确认",
      message: `确定删除通知组「${g.name}」吗？`,
      confirmText: "确认删除",
      tone: "danger",
    });
    if (!ok) return;
    try {
      await api.delete(`/api/v1/feishu/groups/${g.id}`);
      showToast("已删除通知组", "success");
      await loadGroups();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "删除失败", "error");
    }
  };

  const handleTestWebhook = async (webhookId: number) => {
    setTestingId(webhookId);
    try {
      await api.post(`/api/v1/feishu/webhooks/${webhookId}/test`);
      showToast("测试消息推送成功，请在飞书群查收", "success");
      await loadGroups();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "测试推送失败", "error");
    } finally {
      setTestingId(null);
    }
  };

  const openLogsModal = async (g: FeishuGroup) => {
    setLogsGroup(g);
    setLogsLoading(true);
    try {
      const res = await api.get<FeishuSendLogItem[] | { items: FeishuSendLogItem[]; total: number }>(
        `/api/v1/feishu/groups/${g.id}/logs`
      );
      setSendLogs(unwrapList(res).items);
    } catch (err) {
      setSendLogs([]);
      showToast(err instanceof Error ? err.message : "加载推送记录失败", "error");
    } finally {
      setLogsLoading(false);
    }
  };

  const showAllBrandsPill = isSuperAdmin || brands.length > 1;

  return (
    <div className="space-y-6">
      <div
        data-tour="feishu-header"
        className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4"
      >
        <div>
          <h1 className="text-2xl font-extrabold text-[var(--text-main)]">飞书通知组管理</h1>
        </div>
        <PermissionGate perm={PERMS.FEISHU_CREATE}>
          <button
            type="button"
            onClick={openCreate}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-sm font-semibold cursor-pointer self-start sm:self-auto"
          >
            <Plus className="w-4 h-4" />
            新建通知组
          </button>
        </PermissionGate>
      </div>

      {/* Brand Filter Bar */}
      {brands.length > 0 && (
        <div
          data-tour="feishu-brand-filter"
          className="glass-panel rounded-2xl px-4 py-3 border border-[var(--border-subtle)] flex items-center gap-2 flex-wrap"
        >
          <span className="text-xs font-semibold text-[var(--text-muted)] shrink-0 mr-1">
            品牌：
          </span>
          {showAllBrandsPill && (
            <button
              type="button"
              onClick={() => setBrandFilterId(null)}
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
                onClick={() => setBrandFilterId(brand.id)}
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

      {loading && groups.length === 0 ? (
        <div className="text-center py-14 text-sm text-[var(--text-muted)]">加载中...</div>
      ) : groups.length === 0 ? (
        <GlassCard className="p-12 text-center text-sm text-[var(--text-muted)]">
          暂无飞书通知组，请先新建通知组并绑定群机器人 Webhook
        </GlassCard>
      ) : (
        <div data-tour="feishu-groups-list" className="grid grid-cols-1 lg:grid-cols-2 gap-5">
          {groups.map((g) => {
            const brandInfo = g.brand_id ? brandMap.get(g.brand_id) : undefined;
            const brandLabel = g.brand_name || brandInfo?.name;

            return (
              <GlassCard key={g.id} className="p-5 space-y-4">
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2 flex-wrap">
                      <Bell className="w-4 h-4 text-[var(--accent-3)]" />
                      <h3 className="text-base font-bold text-[var(--text-main)]">{g.name}</h3>
                      {brandLabel && (
                        <span className="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full border badge-violet font-medium">
                          <span
                            className="w-2 h-2 rounded-full shrink-0"
                            style={{
                              backgroundColor: brandInfo?.accent_color || "var(--accent-1)",
                            }}
                          />
                          {brandLabel}
                        </span>
                      )}
                      <StatusBadge variant={g.is_active ? "emerald" : "slate"}>
                        {g.is_active ? "已启用" : "已停用"}
                      </StatusBadge>
                    </div>
                    {g.description && (
                      <p className="text-xs text-[var(--text-muted)] mt-1">{g.description}</p>
                    )}
                  </div>

                  <div className="flex items-center gap-1.5 shrink-0">
                    <button
                      type="button"
                      onClick={() => void openLogsModal(g)}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-[var(--surface)] hover:bg-[var(--surface-hover)] border border-[var(--border-subtle)] text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-main)] cursor-pointer"
                      title="推送记录"
                    >
                      <History className="w-3.5 h-3.5" />
                      推送记录
                    </button>
                    <PermissionGate perm={PERMS.FEISHU_UPDATE}>
                      <button
                        type="button"
                        onClick={() => openEdit(g)}
                        className="p-1.5 rounded-lg bg-[var(--surface)] hover:bg-[var(--surface-hover)] border border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
                        title="编辑通知组"
                      >
                        <Pencil className="w-4 h-4" />
                      </button>
                    </PermissionGate>
                    <PermissionGate perm={PERMS.FEISHU_DELETE}>
                      <button
                        type="button"
                        onClick={() => void handleDeleteGroup(g)}
                        className="p-1.5 rounded-lg bg-[var(--surface)] hover:bg-[var(--badge-rose-bg)] border border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--tone-rose-text)] cursor-pointer"
                        title="删除通知组"
                      >
                        <Trash2 className="w-4 h-4" />
                      </button>
                    </PermissionGate>
                  </div>
                </div>

                <div className="space-y-2">
                  <div className="text-xs font-medium text-[var(--text-muted)]">
                    绑定机器人 ({g.webhooks.length})
                  </div>
                  {g.webhooks.length === 0 ? (
                    <div className="text-xs text-[var(--text-muted)] py-3 px-3 rounded-xl bg-[var(--surface-inset)] border border-dashed border-[var(--border-subtle)]">
                      尚未添加 Webhook
                    </div>
                  ) : (
                    g.webhooks.map((wh) => (
                      <div
                        key={wh.id}
                        className="flex items-center justify-between gap-3 px-3.5 py-2.5 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)]"
                      >
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <Webhook className="w-3.5 h-3.5 text-[var(--tone-sky-text)] shrink-0" />
                            <TruncatedText
                              text={wh.name}
                              className="text-sm font-medium text-[var(--text-main)]"
                            />
                            {wh.has_secret && (
                              <span className="text-[10px] px-1.5 py-0.5 rounded border badge-amber">
                                已加签
                              </span>
                            )}
                          </div>
                          <div className="text-[11px] text-[var(--text-muted)] font-mono truncate mt-0.5">
                            {wh.webhook_url_masked ||
                              "https://open.feishu.cn/open-apis/bot/v2/hook/***"}
                          </div>
                          {wh.last_test_at && (
                            <div className="text-[10px] text-[var(--text-muted)] mt-0.5">
                              最近测试: {formatDateTime(wh.last_test_at)} ·{" "}
                                <span
                                  className={
                                    wh.last_test_status === "success"
                                      ? "text-[var(--tone-emerald-text)]"
                                      : "text-[var(--tone-rose-text)]"
                                  }
                                >
                                  {getFeishuTestStatusLabel(wh.last_test_status)}
                                </span>
                            </div>
                          )}
                        </div>

                        <PermissionGate perm={PERMS.FEISHU_TEST}>
                          <button
                            type="button"
                            onClick={() => void handleTestWebhook(wh.id)}
                            disabled={testingId === wh.id}
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium theme-btn-secondary shrink-0 disabled:opacity-50 cursor-pointer"
                          >
                            <Send className="w-3 h-3" />
                            {testingId === wh.id ? "推送中..." : "测试推送"}
                          </button>
                        </PermissionGate>
                      </div>
                    ))
                  )}
                </div>
              </GlassCard>
            );
          })}
        </div>
      )}

      {/* Group Modal */}
      <Modal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        title={editingGroup ? `编辑通知组 · ${editingGroup.name}` : "新建飞书通知组"}
        maxWidthClass="max-w-2xl"
      >
        <form onSubmit={handleSave} className="space-y-4">
          {brands.length > 0 && (
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                所属品牌 {!editingGroup && !isSuperAdmin && brands.length > 1 ? "*" : ""}
              </label>
              {editingGroup ? (
                <div className="px-3.5 py-2 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-sm text-[var(--text-secondary)]">
                  {editingGroup.brand_name ||
                    (editingGroup.brand_id ? brandMap.get(editingGroup.brand_id)?.name : null) ||
                    "未绑定品牌"}
                </div>
              ) : (
                <select
                  value={modalBrandId}
                  onChange={(e) => setModalBrandId(e.target.value)}
                  disabled={!isSuperAdmin && brands.length === 1}
                  className="w-full px-3.5 py-2 rounded-xl theme-select text-sm disabled:opacity-75"
                >
                  {(isSuperAdmin || brands.length > 1) && (
                    <option value="">
                      {isSuperAdmin ? "默认首个启用品牌（或选择品牌）" : "请选择所属品牌"}
                    </option>
                  )}
                  {brands.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name}
                    </option>
                  ))}
                </select>
              )}
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">通知组名称 *</label>
              <input
                type="text"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="如：核心投放运营群"
                className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
              />
            </div>
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">备注说明</label>
              <input
                type="text"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="可选"
                className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
              />
            </div>
          </div>

          <label className="flex items-center gap-2 text-sm text-[var(--text-main)] cursor-pointer">
            <input
              type="checkbox"
              checked={isActive}
              onChange={(e) => setIsActive(e.target.checked)}
              className="accent-[var(--accent-1)]"
            />
            启用该通知组
          </label>

          <div className="space-y-3 pt-2 border-t border-[var(--border-subtle)]">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-[var(--text-muted)]">
                Webhook 列表（编辑时 URL/Secret 留空表示保持原值）
              </span>
              <button
                type="button"
                onClick={addWebhookRow}
                className="text-xs text-[var(--accent-1)] hover:underline flex items-center gap-1 cursor-pointer"
              >
                <Plus className="w-3.5 h-3.5" />
                追加 Webhook
              </button>
            </div>

            {webhooks.map((wh, idx) => (
              <div
                key={idx}
                className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-3.5 space-y-2.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <input
                    type="text"
                    value={wh.name}
                    onChange={(e) => updateWebhookRow(idx, { name: e.target.value })}
                    placeholder="机器人名称"
                    className="flex-1 px-3 py-1.5 rounded-lg theme-input text-xs"
                  />
                  <label className="flex items-center gap-1.5 text-xs text-[var(--text-muted)] cursor-pointer">
                    <input
                      type="checkbox"
                      checked={wh.is_active}
                      onChange={(e) => updateWebhookRow(idx, { is_active: e.target.checked })}
                      className="accent-[var(--accent-1)]"
                    />
                    启用
                  </label>
                  {webhooks.length > 1 && (
                    <button
                      type="button"
                      onClick={() => removeWebhookRow(idx)}
                      className="text-[var(--tone-rose-text)] hover:opacity-80 p-1 cursor-pointer"
                      title="移除"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>
                <input
                  type="text"
                  value={wh.webhook_url}
                  onChange={(e) => updateWebhookRow(idx, { webhook_url: e.target.value })}
                  placeholder={wh.maskedHint || "https://open.feishu.cn/open-apis/bot/v2/hook/..."}
                  className="w-full px-3 py-1.5 rounded-lg theme-input text-xs font-mono"
                />
                <PasswordInput
                  value={wh.secret}
                  onChange={(e) => updateWebhookRow(idx, { secret: e.target.value })}
                  placeholder="可选加签密钥 Secret（不填则不签名）"
                  inputClassName="px-3 py-1.5 rounded-lg theme-input text-xs font-mono"
                />
              </div>
            ))}
          </div>

          <div className="flex justify-end gap-2.5 pt-2">
            <button
              type="button"
              onClick={() => setModalOpen(false)}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={saving}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60 cursor-pointer"
            >
              {saving ? "保存中..." : "保存通知组"}
            </button>
          </div>
        </form>
      </Modal>

      {/* Send Logs Modal */}
      <Modal
        open={Boolean(logsGroup)}
        onClose={() => setLogsGroup(null)}
        title={`推送记录 · ${logsGroup?.name || ""}`}
        maxWidthClass="max-w-2xl"
      >
        {logsLoading ? (
          <div className="text-center py-10 text-sm text-[var(--text-muted)]">加载推送记录中...</div>
        ) : sendLogs.length === 0 ? (
          <div className="text-center py-10 text-sm text-[var(--text-muted)]">暂无推送记录</div>
        ) : (
          <div className="space-y-2.5 max-h-[60vh] overflow-y-auto pr-1">
            {sendLogs.map((log) => (
              <div
                key={log.id}
                className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] p-3 text-xs space-y-1.5"
              >
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="font-semibold text-[var(--text-main)]">
                      {getFeishuSendEventLabel(log.event_type)}
                    </span>
                    <StatusBadge variant={log.success ? "emerald" : "rose"}>
                      {log.success ? "成功" : "失败"}
                    </StatusBadge>
                    {log.webhook_name && (
                      <span className="text-[var(--text-secondary)]">
                        机器人: {log.webhook_name}
                      </span>
                    )}
                    {log.anchor_name && (
                      <span className="text-[var(--accent-3)] font-medium">
                        直播间: {log.anchor_name}
                      </span>
                    )}
                  </div>
                  <span className="text-[var(--text-muted)]">{formatDateTime(log.created_at)}</span>
                </div>
                {log.response_text && (
                  <div className="rounded-lg bg-[var(--surface-inset)] border border-[var(--border-subtle)] px-2.5 py-1.5 text-[11px] text-[var(--text-secondary)] break-all">
                    {log.response_text}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </Modal>
    </div>
  );
}
