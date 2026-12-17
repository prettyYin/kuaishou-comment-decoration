import React, { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  AlertTriangle,
  Bell,
  Check,
  CheckCheck,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  History,
  Info,
  RefreshCw,
  Search,
  X,
  XCircle,
} from "lucide-react";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import type { InAppNotification, InAppNotificationListResponse } from "@/types/api";

const METRIC_HIGHLIGHT_RE =
  /(成功|已回复|实际新增|共查到|已匹配|已完成[（(]?|失败|异常|未查到\/跳过|未查到|跳过|已隐藏|隐藏)(\s*)(\d+(?:\/\d+)?)/g;

const NEGATIVE_KEYWORDS = new Set([
  "失败",
  "异常",
  "未查到/跳过",
  "未查到",
  "跳过",
  "已隐藏",
  "隐藏",
]);

const CATEGORY_LABELS: Record<string, string> = {
  packaging_order_completed: "包装完成",
  balance_low: "余额告警",
  auto_packaging_error: "自动化异常",
  session_alert: "登录态告警",
  session_recovery_pending: "恢复提醒",
};

const CATEGORY_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "", label: "全部类型" },
  { value: "packaging_order_completed", label: "包装完成" },
  { value: "balance_low", label: "余额告警" },
  { value: "auto_packaging_error", label: "自动化异常" },
  { value: "session_alert", label: "登录态告警" },
  { value: "session_recovery_pending", label: "恢复提醒" },
];

function renderHighlightedNotificationText(text: string): React.ReactNode {
  if (!text) return text;
  const parts: React.ReactNode[] = [];
  let lastIdx = 0;
  let match: RegExpExecArray | null;
  METRIC_HIGHLIGHT_RE.lastIndex = 0;
  while ((match = METRIC_HIGHLIGHT_RE.exec(text)) !== null) {
    const [full, keyword, space, numStr] = match;
    if (match.index > lastIdx) {
      parts.push(text.slice(lastIdx, match.index));
    }
    const isNegative = NEGATIVE_KEYWORDS.has(keyword);
    const colorClass = isNegative
      ? "text-[var(--tone-rose-text)]"
      : "text-[var(--tone-emerald-text)]";
    parts.push(
      <React.Fragment key={`${match.index}-${full}`}>
        <span>{keyword}</span>
        {space}
        <span className={`text-sm font-extrabold mx-0.5 tabular-nums ${colorClass}`}>
          {numStr}
        </span>
      </React.Fragment>
    );
    lastIdx = match.index + full.length;
  }
  if (lastIdx === 0) return text;
  if (lastIdx < text.length) {
    parts.push(text.slice(lastIdx));
  }
  return parts;
}

export function NotificationBell() {
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const panelRef = useRef<HTMLDivElement | null>(null);
  const refreshResetTimerRef = useRef<number | null>(null);

  // Dropdown state
  const [open, setOpen] = useState(false);
  const [unreadCount, setUnreadCount] = useState(0);
  const [items, setItems] = useState<InAppNotification[]>([]);
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [refreshState, setRefreshState] = useState<"idle" | "refreshing" | "done">("idle");
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [markingAll, setMarkingAll] = useState(false);
  const [coords, setCoords] = useState<{ top: number; right: number }>({ top: 56, right: 16 });

  // History modal state
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyItems, setHistoryItems] = useState<InAppNotification[]>([]);
  const [historyTotal, setHistoryTotal] = useState(0);
  const [historyPage, setHistoryPage] = useState(1);
  const [historyPageSize, setHistoryPageSize] = useState(20);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historySearchInput, setHistorySearchInput] = useState("");
  const [historyKeyword, setHistoryKeyword] = useState("");
  const [historyCategory, setHistoryCategory] = useState("");
  const [historyReadStatus, setHistoryReadStatus] = useState<"" | "unread" | "read">("");

  const fetchUnreadCount = useCallback(async () => {
    try {
      const res = await api.get<{ unread_count: number }>("/api/v1/notifications/unread-count");
      setUnreadCount(Number(res.unread_count || 0));
    } catch {
      // Silent background poll
    }
  }, []);

  const fetchNotifications = useCallback(
    async (targetPage = 1, append = false) => {
      if (append) {
        setLoadingMore(true);
      } else {
        setLoading(true);
      }
      try {
        const res = await api.get<InAppNotificationListResponse>("/api/v1/notifications", {
          page: targetPage,
          page_size: 20,
          unread_only: unreadOnly || undefined,
        });
        const nextItems = res.items || [];
        setItems((prev) => {
          if (!append) return nextItems;
          const seen = new Set(prev.map((x) => x.id));
          return [...prev, ...nextItems.filter((x) => !seen.has(x.id))];
        });
        setPage(targetPage);
        setTotal(Number(res.total || 0));
        setUnreadCount(Number(res.unread_count || 0));
      } catch {
        // Keep UI quiet on transient failure
      } finally {
        if (append) {
          setLoadingMore(false);
        } else {
          setLoading(false);
        }
      }
    },
    [unreadOnly]
  );

  const fetchHistoryNotifications = useCallback(async () => {
    setHistoryLoading(true);
    try {
      const res = await api.get<InAppNotificationListResponse>("/api/v1/notifications", {
        page: historyPage,
        page_size: historyPageSize,
        read_status: historyReadStatus || undefined,
        category: historyCategory || undefined,
        keyword: historyKeyword || undefined,
      });
      setHistoryItems(res.items || []);
      setHistoryTotal(Number(res.total || 0));
      setUnreadCount(Number(res.unread_count || 0));
    } catch {
      // Keep UI quiet on transient failure
    } finally {
      setHistoryLoading(false);
    }
  }, [historyPage, historyPageSize, historyReadStatus, historyCategory, historyKeyword]);

  useEffect(() => {
    void fetchUnreadCount();
    const timer = window.setInterval(() => {
      void fetchUnreadCount();
    }, 30000);
    return () => window.clearInterval(timer);
  }, [fetchUnreadCount]);

  useEffect(() => {
    if (open) {
      void fetchNotifications(1, false);
    }
  }, [open, fetchNotifications]);

  useEffect(() => {
    if (historyOpen) {
      void fetchHistoryNotifications();
    }
  }, [historyOpen, fetchHistoryNotifications]);

  // Debounce search keyword in history modal
  useEffect(() => {
    if (!historyOpen) return;
    const timer = window.setTimeout(() => {
      const trimmed = historySearchInput.trim();
      setHistoryKeyword((prev) => {
        if (prev !== trimmed) {
          setHistoryPage(1);
        }
        return trimmed;
      });
    }, 300);
    return () => window.clearTimeout(timer);
  }, [historySearchInput, historyOpen]);

  useEffect(() => {
    return () => {
      if (refreshResetTimerRef.current !== null) {
        window.clearTimeout(refreshResetTimerRef.current);
      }
    };
  }, []);

  const handleManualRefresh = async () => {
    if (refreshResetTimerRef.current !== null) {
      window.clearTimeout(refreshResetTimerRef.current);
      refreshResetTimerRef.current = null;
    }
    setRefreshState("refreshing");
    try {
      await Promise.all([
        fetchNotifications(1, false),
        new Promise((resolve) => window.setTimeout(resolve, 450)),
      ]);
      setRefreshState("done");
      refreshResetTimerRef.current = window.setTimeout(() => {
        setRefreshState("idle");
        refreshResetTimerRef.current = null;
      }, 1200);
    } catch {
      setRefreshState("idle");
    }
  };

  const updatePosition = useCallback(() => {
    if (!btnRef.current) return;
    const rect = btnRef.current.getBoundingClientRect();
    setCoords({
      top: Math.round(rect.bottom + 8),
      right: Math.max(12, Math.round(window.innerWidth - rect.right)),
    });
  }, []);

  useEffect(() => {
    if (!open) return;
    updatePosition();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    const onClickOutside = (e: MouseEvent) => {
      const target = e.target as Node;
      if (
        btnRef.current?.contains(target) ||
        panelRef.current?.contains(target)
      ) {
        return;
      }
      setOpen(false);
    };
    window.addEventListener("resize", updatePosition);
    window.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onClickOutside);
    return () => {
      window.removeEventListener("resize", updatePosition);
      window.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onClickOutside);
    };
  }, [open, updatePosition]);

  useEffect(() => {
    if (!historyOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setHistoryOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [historyOpen]);

  const handleMarkAllRead = async () => {
    setMarkingAll(true);
    try {
      await api.post("/api/v1/notifications/read-all");
      setItems((prev) =>
        unreadOnly ? [] : prev.map((n) => ({ ...n, is_read: true }))
      );
      if (unreadOnly) {
        setTotal(0);
      }
      setHistoryItems((prev) =>
        historyReadStatus === "unread" ? [] : prev.map((n) => ({ ...n, is_read: true }))
      );
      if (historyReadStatus === "unread") {
        setHistoryTotal(0);
      }
      setUnreadCount(0);
    } finally {
      setMarkingAll(false);
    }
  };

  const handleItemClick = async (item: InAppNotification) => {
    if (!item.is_read) {
      setItems((prev) =>
        unreadOnly
          ? prev.filter((n) => n.id !== item.id)
          : prev.map((n) => (n.id === item.id ? { ...n, is_read: true } : n))
      );
      if (unreadOnly) {
        setTotal((t) => Math.max(0, t - 1));
      }
      setHistoryItems((prev) =>
        historyReadStatus === "unread"
          ? prev.filter((n) => n.id !== item.id)
          : prev.map((n) => (n.id === item.id ? { ...n, is_read: true } : n))
      );
      if (historyReadStatus === "unread") {
        setHistoryTotal((t) => Math.max(0, t - 1));
      }
      setUnreadCount((c) => Math.max(0, c - 1));
      api.post(`/api/v1/notifications/${item.id}/read`).catch(() => {});
    }
  };

  const handleDropdownScroll = (e: React.UIEvent<HTMLDivElement>) => {
    const el = e.currentTarget;
    if (
      el.scrollHeight - el.scrollTop - el.clientHeight < 60 &&
      !loading &&
      !loadingMore &&
      items.length < total
    ) {
      void fetchNotifications(page + 1, true);
    }
  };

  const openHistoryModal = () => {
    setOpen(false);
    setHistoryPage(1);
    setHistoryOpen(true);
  };

  const renderLevelIcon = (level: string) => {
    switch (level) {
      case "success":
        return <CheckCircle2 className="w-4 h-4 text-[var(--tone-emerald-text)] shrink-0 mt-0.5" />;
      case "warning":
        return <AlertTriangle className="w-4 h-4 text-[var(--tone-amber-text)] shrink-0 mt-0.5" />;
      case "error":
        return <XCircle className="w-4 h-4 text-[var(--tone-rose-text)] shrink-0 mt-0.5" />;
      default:
        return <Info className="w-4 h-4 text-[var(--tone-sky-text)] shrink-0 mt-0.5" />;
    }
  };

  const historyTotalPages = Math.max(1, Math.ceil(historyTotal / historyPageSize));

  return (
    <>
      <button
        ref={btnRef}
        type="button"
        onClick={() => {
          updatePosition();
          setOpen((v) => !v);
        }}
        className="relative inline-flex items-center justify-center w-9 h-9 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)] text-[var(--text-main)] transition-colors cursor-pointer"
        title="通知"
        aria-label="通知"
      >
        <Bell className="w-4 h-4" />
        {unreadCount > 0 && (
          <span className="absolute -top-1 -right-1 min-w-[18px] h-[18px] px-1 rounded-full bg-rose-500 text-white text-[10px] font-bold flex items-center justify-center leading-none shadow-sm">
            {unreadCount > 99 ? "99+" : unreadCount}
          </span>
        )}
      </button>

      {open &&
        createPortal(
          <div
            ref={panelRef}
            style={{ top: `${coords.top}px`, right: `${coords.right}px` }}
            className="fixed z-[90] w-[390px] max-w-[calc(100vw-24px)] rounded-2xl bg-[var(--modal-bg)] border border-[var(--border-strong)] shadow-2xl overflow-hidden"
          >
            {/* Header */}
            <div className="px-4 py-3 border-b border-[var(--border-subtle)] flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="text-sm font-bold text-[var(--text-main)]">通知</span>
                {unreadCount > 0 && (
                  <span className="text-[11px] px-2 py-0.5 rounded-full border badge-rose font-medium">
                    {unreadCount} 未读
                  </span>
                )}
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => void handleManualRefresh()}
                  disabled={refreshState === "refreshing" || loading}
                  className={`inline-flex items-center gap-1 px-2 py-1 rounded-lg text-[11px] border transition-all cursor-pointer disabled:cursor-wait ${
                    refreshState === "refreshing"
                      ? "border-[var(--accent-1)] bg-[var(--surface-hover)] text-[var(--text-main)]"
                      : refreshState === "done"
                      ? "border-[var(--badge-emerald-border)] bg-[var(--badge-emerald-bg)] text-[var(--tone-emerald-text)] font-medium"
                      : "border-transparent text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)]"
                  }`}
                  title="刷新通知"
                >
                  {refreshState === "done" ? (
                    <Check className="w-3.5 h-3.5" />
                  ) : (
                    <RefreshCw
                      className={`w-3.5 h-3.5 ${
                        refreshState === "refreshing" || loading ? "animate-spin" : ""
                      }`}
                    />
                  )}
                  <span>
                    {refreshState === "refreshing"
                      ? "刷新中..."
                      : refreshState === "done"
                      ? "已刷新"
                      : "刷新"}
                  </span>
                </button>
                <button
                  type="button"
                  disabled={markingAll || unreadCount === 0}
                  onClick={() => void handleMarkAllRead()}
                  className="inline-flex items-center gap-1 px-2 py-1 rounded-lg text-[11px] theme-btn-secondary disabled:opacity-40 cursor-pointer"
                >
                  <CheckCheck className="w-3.5 h-3.5" />
                  全部已读
                </button>
              </div>
            </div>

            {/* Filter tabs */}
            <div className="px-4 py-2 border-b border-[var(--border-subtle)] flex items-center gap-2 text-xs">
              <button
                type="button"
                onClick={() => setUnreadOnly(false)}
                className={`px-2.5 py-1 rounded-lg cursor-pointer transition-colors ${
                  !unreadOnly
                    ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] font-semibold"
                    : "text-[var(--text-muted)] hover:text-[var(--text-main)]"
                }`}
              >
                全部
              </button>
              <button
                type="button"
                onClick={() => setUnreadOnly(true)}
                className={`px-2.5 py-1 rounded-lg cursor-pointer transition-colors ${
                  unreadOnly
                    ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] font-semibold"
                    : "text-[var(--text-muted)] hover:text-[var(--text-main)]"
                }`}
              >
                仅看未读
              </button>
            </div>

            {/* List */}
            <div
              onScroll={handleDropdownScroll}
              className={`max-h-[390px] overflow-y-auto divide-y divide-[var(--border-subtle)] transition-opacity duration-200 ${
                refreshState === "refreshing" ? "opacity-60" : "opacity-100"
              }`}
            >
              {loading && items.length === 0 ? (
                <div className="py-10 text-center text-xs text-[var(--text-muted)]">
                  加载通知中...
                </div>
              ) : items.length === 0 ? (
                <div className="py-10 text-center text-xs text-[var(--text-muted)]">
                  {unreadOnly ? "暂无未读通知" : "暂无通知"}
                </div>
              ) : (
                <>
                  {items.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => void handleItemClick(item)}
                      className={`w-full text-left px-4 py-3 flex items-start gap-2.5 transition-colors hover:bg-[var(--surface-hover)] cursor-pointer ${
                        item.is_read ? "opacity-75" : "bg-[var(--surface-inset)]"
                      }`}
                    >
                      {renderLevelIcon(item.level)}
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-xs font-semibold text-[var(--text-main)] truncate">
                            {renderHighlightedNotificationText(item.title)}
                          </span>
                          {!item.is_read && (
                            <span className="w-2 h-2 rounded-full bg-rose-500 shrink-0" />
                          )}
                        </div>
                        <p className="text-[11px] text-[var(--text-secondary)] leading-relaxed break-words">
                          {renderHighlightedNotificationText(item.content)}
                        </p>
                        <div className="text-[10px] text-[var(--text-muted)]">
                          {formatDateTime(item.created_at)}
                        </div>
                      </div>
                    </button>
                  ))}
                  {items.length < total ? (
                    <button
                      type="button"
                      disabled={loadingMore}
                      onClick={() => void fetchNotifications(page + 1, true)}
                      className="w-full py-2.5 text-center text-[11px] text-[var(--accent-1)] hover:bg-[var(--surface-hover)] transition-colors cursor-pointer disabled:opacity-60"
                    >
                      {loadingMore
                        ? "正在加载更多..."
                        : `加载更多（已显示 ${items.length} / ${total} 条）`}
                    </button>
                  ) : (
                    <div className="py-2 text-center text-[10px] text-[var(--text-muted)]">
                      已显示全部 {total} 条通知
                    </div>
                  )}
                </>
              )}
            </div>

            {/* Footer */}
            <div className="px-4 py-2.5 border-t border-[var(--border-subtle)] bg-[var(--surface)] flex items-center justify-between gap-2">
              <span className="text-[11px] text-[var(--text-muted)] tabular-nums">
                共 {total} 条
              </span>
              <button
                type="button"
                onClick={openHistoryModal}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11px] font-medium text-[var(--text-main)] hover:bg-[var(--surface-hover)] border border-[var(--border-subtle)] transition-colors cursor-pointer"
              >
                <History className="w-3.5 h-3.5" />
                <span>查看全部历史通知</span>
              </button>
            </div>
          </div>,
          document.body
        )}

      {historyOpen &&
        createPortal(
          <div
            className="fixed inset-0 z-[95] flex items-center justify-center bg-black/60 backdrop-blur-xs p-4"
            onMouseDown={(e) => {
              if (e.target === e.currentTarget) {
                setHistoryOpen(false);
              }
            }}
          >
            <div className="w-[780px] max-w-[calc(100vw-32px)] max-h-[85vh] flex flex-col rounded-2xl bg-[var(--modal-bg)] border border-[var(--border-strong)] shadow-2xl overflow-hidden">
              {/* Modal Header */}
              <div className="px-5 py-3.5 border-b border-[var(--border-subtle)] flex items-center justify-between gap-3 shrink-0">
                <div className="flex items-center gap-2.5">
                  <History className="w-4 h-4 text-[var(--accent-1)]" />
                  <span className="text-sm font-bold text-[var(--text-main)]">全部历史通知</span>
                  {unreadCount > 0 && (
                    <span className="text-[11px] px-2 py-0.5 rounded-full border badge-rose font-medium">
                      {unreadCount} 未读
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={historyLoading}
                    onClick={() => void fetchHistoryNotifications()}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)] transition-colors cursor-pointer disabled:opacity-50"
                  >
                    <RefreshCw className={`w-3.5 h-3.5 ${historyLoading ? "animate-spin" : ""}`} />
                    <span>刷新</span>
                  </button>
                  <button
                    type="button"
                    disabled={markingAll || unreadCount === 0}
                    onClick={() => void handleMarkAllRead()}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs theme-btn-secondary disabled:opacity-40 cursor-pointer"
                  >
                    <CheckCheck className="w-3.5 h-3.5" />
                    <span>全部已读</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setHistoryOpen(false)}
                    className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)] transition-colors cursor-pointer"
                    aria-label="关闭"
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>
              </div>

              {/* Filter Bar */}
              <div className="px-5 py-3 border-b border-[var(--border-subtle)] bg-[var(--surface)] flex flex-wrap items-center gap-2.5 shrink-0">
                <div className="relative flex-1 min-w-[220px]">
                  <Search className="w-3.5 h-3.5 text-[var(--text-muted)] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
                  <input
                    type="text"
                    value={historySearchInput}
                    onChange={(e) => setHistorySearchInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        setHistoryPage(1);
                        setHistoryKeyword(historySearchInput.trim());
                      }
                    }}
                    placeholder="搜索通知标题或正文（如订单号、素材名）..."
                    className="w-full pl-8 pr-7 py-1.5 rounded-lg text-xs bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-[var(--text-main)] placeholder:text-[var(--text-muted)] focus:outline-none focus:border-[var(--accent-1)]"
                  />
                  {historySearchInput && (
                    <button
                      type="button"
                      onClick={() => {
                        setHistorySearchInput("");
                        setHistoryKeyword("");
                        setHistoryPage(1);
                      }}
                      className="absolute right-2 top-1/2 -translate-y-1/2 text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
                      aria-label="清空搜索"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>

                <select
                  value={historyCategory}
                  onChange={(e) => {
                    setHistoryCategory(e.target.value);
                    setHistoryPage(1);
                  }}
                  className="px-2.5 py-1.5 rounded-lg text-xs bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-[var(--text-main)] focus:outline-none focus:border-[var(--accent-1)] cursor-pointer"
                >
                  {CATEGORY_OPTIONS.map((opt) => (
                    <option key={opt.value || "all"} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>

                <div className="inline-flex items-center rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-0.5 text-xs">
                  {(
                    [
                      { value: "", label: "全部" },
                      { value: "unread", label: "未读" },
                      { value: "read", label: "已读" },
                    ] as const
                  ).map((opt) => (
                    <button
                      key={opt.value || "all"}
                      type="button"
                      onClick={() => {
                        setHistoryReadStatus(opt.value);
                        setHistoryPage(1);
                      }}
                      className={`px-2.5 py-1 rounded-md transition-colors cursor-pointer ${
                        historyReadStatus === opt.value
                          ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] font-semibold"
                          : "text-[var(--text-muted)] hover:text-[var(--text-main)]"
                      }`}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>

              {/* Modal List */}
              <div className="flex-1 overflow-y-auto divide-y divide-[var(--border-subtle)]">
                {historyLoading && historyItems.length === 0 ? (
                  <div className="py-16 text-center text-xs text-[var(--text-muted)]">
                    加载历史通知中...
                  </div>
                ) : historyItems.length === 0 ? (
                  <div className="py-16 text-center text-xs text-[var(--text-muted)]">
                    暂无符合条件的历史通知
                  </div>
                ) : (
                  historyItems.map((item) => {
                    const catLabel = CATEGORY_LABELS[item.category] || item.category;
                    return (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => void handleItemClick(item)}
                        className={`w-full text-left px-5 py-3.5 flex items-start gap-3 transition-colors hover:bg-[var(--surface-hover)] cursor-pointer ${
                          item.is_read ? "opacity-80" : "bg-[var(--surface-inset)]"
                        }`}
                      >
                        {renderLevelIcon(item.level)}
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-2 min-w-0">
                              <span className="text-xs font-semibold text-[var(--text-main)] truncate">
                                {renderHighlightedNotificationText(item.title)}
                              </span>
                              <span className="text-[10px] px-1.5 py-0.5 rounded-md border border-[var(--border-subtle)] bg-[var(--surface)] text-[var(--text-muted)] shrink-0">
                                {catLabel}
                              </span>
                            </div>
                            <div className="flex items-center gap-2 shrink-0">
                              <span className="text-[11px] text-[var(--text-muted)] tabular-nums">
                                {formatDateTime(item.created_at)}
                              </span>
                              {!item.is_read && (
                                <span className="w-2 h-2 rounded-full bg-rose-500" />
                              )}
                            </div>
                          </div>
                          <p className="text-xs text-[var(--text-secondary)] leading-relaxed break-words">
                            {renderHighlightedNotificationText(item.content)}
                          </p>
                        </div>
                      </button>
                    );
                  })
                )}
              </div>

              {/* Pagination Footer */}
              <div className="px-5 py-3 border-t border-[var(--border-subtle)] bg-[var(--surface)] flex items-center justify-between gap-3 shrink-0 text-xs">
                <span className="text-[var(--text-muted)] tabular-nums">
                  共 {historyTotal} 条 · 第 {historyPage} / {historyTotalPages} 页
                </span>
                <div className="flex items-center gap-2">
                  <select
                    value={historyPageSize}
                    onChange={(e) => {
                      setHistoryPageSize(Number(e.target.value));
                      setHistoryPage(1);
                    }}
                    className="px-2 py-1 rounded-lg text-xs bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-[var(--text-main)] cursor-pointer"
                  >
                    <option value={20}>20 条/页</option>
                    <option value={50}>50 条/页</option>
                  </select>
                  <button
                    type="button"
                    disabled={historyPage <= 1 || historyLoading}
                    onClick={() => setHistoryPage((p) => Math.max(1, p - 1))}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] text-[var(--text-main)] hover:bg-[var(--surface-hover)] disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
                  >
                    <ChevronLeft className="w-3.5 h-3.5" />
                    <span>上一页</span>
                  </button>
                  <button
                    type="button"
                    disabled={historyPage >= historyTotalPages || historyLoading}
                    onClick={() => setHistoryPage((p) => Math.min(historyTotalPages, p + 1))}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] text-[var(--text-main)] hover:bg-[var(--surface-hover)] disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
                  >
                    <span>下一页</span>
                    <ChevronRight className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            </div>
          </div>,
          document.body
        )}
    </>
  );
}
