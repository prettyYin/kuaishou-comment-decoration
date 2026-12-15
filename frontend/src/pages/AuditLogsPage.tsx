import React, { useCallback, useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, FileSearch, RefreshCw, Search } from "lucide-react";
import { GlassCard } from "@/components/GlassCard";
import { StatusBadge } from "@/components/StatusBadge";
import { useToast } from "@/components/Toast";
import { api, unwrapList } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import type { AuditLogRecord } from "@/types/api";

const ACTION_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "", label: "全部动作" },
  { value: "login", label: "登录系统" },
  { value: "change_password", label: "修改密码" },
  { value: "create", label: "新增 / 创建" },
  { value: "update", label: "编辑 / 更新" },
  { value: "delete", label: "删除" },
  { value: "reorder", label: "拖拽排序" },
  { value: "probe_test", label: "探测 / 测试 / 同步" },
  { value: "business_exec", label: "业务执行（下单/打标/删除）" },
];

const RESOURCE_TYPE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "", label: "全部资源类型" },
  { value: "auth", label: "认证与密码" },
  { value: "rbac", label: "用户与权限" },
  { value: "brands", label: "品牌与商品" },
  { value: "live", label: "直播间监控" },
  { value: "feishu", label: "飞书通知组" },
  { value: "materials", label: "素材台账" },
  { value: "comments", label: "包装内容库" },
  { value: "packaging", label: "包装订单与嗨创" },
  { value: "visibility", label: "视频可见性" },
  { value: "system", label: "系统配置与凭据" },
];

export function AuditLogsPage() {
  const { showToast } = useToast();
  const [logs, setLogs] = useState<AuditLogRecord[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [expandedId, setExpandedId] = useState<number | null>(null);

  // Filters
  const [username, setUsername] = useState("");
  const [action, setAction] = useState("");
  const [resourceType, setResourceType] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [page, setPage] = useState(1);
  const pageSize = 25;

  const dateFromRef = useRef<HTMLInputElement | null>(null);
  const dateToRef = useRef<HTMLInputElement | null>(null);

  const openDatePicker = (ref: React.RefObject<HTMLInputElement | null>) => {
    const el = ref.current;
    if (!el) return;
    try {
      el.showPicker?.();
    } catch {
      // ignore on browsers/environments where showPicker throws
    }
    el.focus();
  };

  const loadLogs = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.get<
        AuditLogRecord[] | { items: AuditLogRecord[]; total: number }
      >("/api/v1/audit/logs", {
        page,
        page_size: pageSize,
        username: username.trim() || undefined,
        action: action.trim() || undefined,
        resource_type: resourceType.trim() || undefined,
        start_at: dateFrom ? `${dateFrom}T00:00:00` : undefined,
        end_at: dateTo ? `${dateTo}T23:59:59` : undefined,
      });
      const { items, total: t } = unwrapList(res);
      setLogs(items);
      setTotal(t);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "加载审计日志失败", "error");
    } finally {
      setLoading(false);
    }
  }, [page, username, action, resourceType, dateFrom, dateTo, showToast]);

  useEffect(() => {
    void loadLogs();
  }, [loadLogs]);

  const totalPages = Math.max(1, Math.ceil(total / pageSize));

  return (
    <div className="space-y-6">
      <div
        data-tour="audit-header"
        className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4"
      >
        <div>
          <h1 className="text-2xl font-extrabold text-[var(--text-main)] flex items-center gap-2">
            <FileSearch className="w-6 h-6 text-[var(--accent-3)]" />
            全量操作审计日志
          </h1>
        </div>
        <button
          type="button"
          onClick={() => void loadLogs()}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-sm self-start sm:self-auto cursor-pointer"
        >
          <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
          刷新
        </button>
      </div>

      {/* Filters */}
      <GlassCard data-tour="audit-filters" className="p-4">
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3">
          <div className="relative">
            <Search className="w-4 h-4 text-[var(--text-muted)] absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={username}
              onChange={(e) => {
                setUsername(e.target.value);
                setPage(1);
              }}
              placeholder="搜索操作人（用户名或用户昵称）"
              className="w-full pl-9 pr-3 py-2 rounded-xl theme-input text-xs"
            />
          </div>
          <select
            value={action}
            onChange={(e) => {
              setAction(e.target.value);
              setPage(1);
            }}
            aria-label="动作筛选"
            className="px-3 py-2 rounded-xl theme-select text-xs cursor-pointer"
          >
            {ACTION_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
          <select
            value={resourceType}
            onChange={(e) => {
              setResourceType(e.target.value);
              setPage(1);
            }}
            aria-label="资源类型筛选"
            className="px-3 py-2 rounded-xl theme-select text-xs cursor-pointer"
          >
            {RESOURCE_TYPE_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
          <div
            onClick={() => openDatePicker(dateFromRef)}
            className="cursor-pointer rounded-xl"
          >
            <input
              ref={dateFromRef}
              type="date"
              aria-label="开始日期"
              value={dateFrom}
              onClick={() => openDatePicker(dateFromRef)}
              onChange={(e) => {
                setDateFrom(e.target.value);
                setPage(1);
              }}
              className="w-full px-3 py-2 rounded-xl theme-input text-xs cursor-pointer"
            />
          </div>
          <div
            onClick={() => openDatePicker(dateToRef)}
            className="cursor-pointer rounded-xl"
          >
            <input
              ref={dateToRef}
              type="date"
              aria-label="结束日期"
              value={dateTo}
              onClick={() => openDatePicker(dateToRef)}
              onChange={(e) => {
                setDateTo(e.target.value);
                setPage(1);
              }}
              className="w-full px-3 py-2 rounded-xl theme-input text-xs cursor-pointer"
            />
          </div>
        </div>
      </GlassCard>

      {/* Table */}
      <GlassCard data-tour="audit-table" className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="theme-table-head text-xs">
                <th className="py-3 px-4 w-8" />
                <th className="py-3 px-4">时间</th>
                <th className="py-3 px-4">操作人</th>
                <th className="py-3 px-4">动作 / 资源</th>
                <th className="py-3 px-4">请求路径</th>
                <th className="py-3 px-4">状态码</th>
                <th className="py-3 px-4">IP</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)] text-xs">
              {loading && logs.length === 0 ? (
                <tr>
                  <td colSpan={7} className="py-10 text-center text-[var(--text-muted)]">
                    加载审计日志中...
                  </td>
                </tr>
              ) : logs.length === 0 ? (
                <tr>
                  <td colSpan={7} className="py-10 text-center text-[var(--text-muted)]">
                    暂无符合条件的审计日志
                  </td>
                </tr>
              ) : (
                logs.map((log) => {
                  const isOpen = expandedId === log.id;
                  return (
                    <React.Fragment key={log.id}>
                      <tr
                        onClick={() => setExpandedId(isOpen ? null : log.id)}
                        className="hover:bg-[var(--surface-hover)] cursor-pointer transition-colors"
                      >
                        <td className="py-3 px-4 text-[var(--text-muted)]">
                          {isOpen ? (
                            <ChevronDown className="w-4 h-4" />
                          ) : (
                            <ChevronRight className="w-4 h-4" />
                          )}
                        </td>
                        <td className="py-3 px-4 text-[var(--text-muted)] whitespace-nowrap">
                          {formatDateTime(log.created_at)}
                        </td>
                        <td className="py-3 px-4 text-[var(--text-main)] font-medium">
                          {log.display_name || log.username || "匿名用户"}
                        </td>
                        <td className="py-3 px-4">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="text-[var(--text-main)] font-medium">
                              {log.action_description || log.action_label || log.action}
                            </span>
                            <span className="text-[11px] px-1.5 py-0.5 rounded bg-[var(--surface-alt)] border border-[var(--border-subtle)] text-[var(--text-muted)]">
                              {log.resource_label || log.resource_type}
                            </span>
                          </div>
                        </td>
                        <td className="py-3 px-4 font-mono text-[var(--text-main)]">
                          <span className="text-[var(--tone-sky-text)] mr-1.5">{log.method}</span>
                          {log.path}
                        </td>
                        <td className="py-3 px-4">
                          <StatusBadge
                            variant={log.status_code < 400 ? "emerald" : "rose"}
                          >
                            {log.status_code}
                          </StatusBadge>
                        </td>
                        <td className="py-3 px-4 font-mono text-[var(--text-muted)]">
                          {log.ip_address || "—"}
                        </td>
                      </tr>
                      {isOpen && (
                        <tr className="bg-[var(--surface-alt)]">
                          <td colSpan={7} className="p-4">
                            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                              <div>
                                <div className="text-[11px] font-semibold text-[var(--text-muted)] mb-1.5">
                                  脱敏请求摘要 (request_summary)
                                </div>
                                <pre className="p-3 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-[11px] text-[var(--text-secondary)] overflow-x-auto max-h-60">
                                  {JSON.stringify(log.request_summary ?? {}, null, 2)}
                                </pre>
                              </div>
                              <div>
                                <div className="text-[11px] font-semibold text-[var(--text-muted)] mb-1.5">
                                  脱敏响应摘要 (response_summary)
                                </div>
                                <pre className="p-3 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-[11px] text-[var(--text-secondary)] overflow-x-auto max-h-60">
                                  {JSON.stringify(log.response_summary ?? {}, null, 2)}
                                </pre>
                              </div>
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        {total > pageSize && (
          <div className="px-4 py-3 border-t border-[var(--border-subtle)] flex items-center justify-between text-xs text-[var(--text-muted)]">
            <span>
              共 {total} 条记录 · 第 {page} / {totalPages} 页
            </span>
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
        )}
      </GlassCard>
    </div>
  );
}
