import React, { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  AlertTriangle,
  Bell,
  Check,
  CheckCheck,
  CheckCircle2,
  Info,
  RefreshCw,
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

  const [open, setOpen] = useState(false);
  const [unreadCount, setUnreadCount] = useState(0);
  const [items, setItems] = useState<InAppNotification[]>([]);
  const [loading, setLoading] = useState(false);
  const [refreshState, setRefreshState] = useState<"idle" | "refreshing" | "done">("idle");
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [markingAll, setMarkingAll] = useState(false);
  const [coords, setCoords] = useState<{ top: number; right: number }>({ top: 56, right: 16 });

  const fetchUnreadCount = useCallback(async () => {
    try {
      const res = await api.get<{ unread_count: number }>("/api/v1/notifications/unread-count");
      setUnreadCount(Number(res.unread_count || 0));
    } catch {
      // Silent background poll
    }
  }, []);

  const fetchNotifications = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.get<InAppNotificationListResponse>("/api/v1/notifications", {
        page: 1,
        page_size: 20,
        unread_only: unreadOnly || undefined,
      });
      setItems(res.items || []);
      setUnreadCount(Number(res.unread_count || 0));
    } catch {
      // Keep UI quiet on transient failure
    } finally {
      setLoading(false);
    }
  }, [unreadOnly]);

  useEffect(() => {
    void fetchUnreadCount();
    const timer = window.setInterval(() => {
      void fetchUnreadCount();
    }, 30000);
    return () => window.clearInterval(timer);
  }, [fetchUnreadCount]);

  useEffect(() => {
    if (open) {
      void fetchNotifications();
    }
  }, [open, fetchNotifications]);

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
        fetchNotifications(),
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

  const handleMarkAllRead = async () => {
    setMarkingAll(true);
    try {
      await api.post("/api/v1/notifications/read-all");
      setItems((prev) =>
        unreadOnly ? [] : prev.map((n) => ({ ...n, is_read: true }))
      );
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
      setUnreadCount((c) => Math.max(0, c - 1));
      api.post(`/api/v1/notifications/${item.id}/read`).catch(() => {});
    }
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
              className={`max-h-[420px] overflow-y-auto divide-y divide-[var(--border-subtle)] transition-opacity duration-200 ${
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
                items.map((item) => (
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
                ))
              )}
            </div>
          </div>,
          document.body
        )}
    </>
  );
}
