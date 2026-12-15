import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { CheckCheck, Megaphone, Pin, Plus, Trash2, X } from "lucide-react";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDateTime } from "@/lib/format";
import { PERMS } from "@/lib/permissions";
import { useToast } from "@/components/Toast";

export interface AnnouncementItem {
  id: number;
  title: string;
  content: string;
  category: "announcement" | "changelog" | string;
  version?: string | null;
  is_pinned: boolean;
  is_read: boolean;
  created_by?: number | null;
  created_at: string;
  updated_at: string;
}

export function AnnouncementBell() {
  const { can } = useAuth();
  const { showToast } = useToast();
  const canRead = can(PERMS.ANNOUNCEMENT_READ);
  const canCreate = can(PERMS.ANNOUNCEMENT_CREATE);
  const canDelete = can(PERMS.ANNOUNCEMENT_DELETE);

  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<"announcement" | "changelog">("announcement");
  const [items, setItems] = useState<AnnouncementItem[]>([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [loading, setLoading] = useState(false);
  const [composeOpen, setComposeOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [category, setCategory] = useState<"announcement" | "changelog">("announcement");
  const [version, setVersion] = useState("");
  const [isPinned, setIsPinned] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const btnRef = useRef<HTMLButtonElement | null>(null);
  const panelRef = useRef<HTMLDivElement | null>(null);

  const fetchUnread = useCallback(async () => {
    if (!canRead) return;
    try {
      const res = await api.get<{ unread_count: number }>("/api/v1/announcements/unread-count");
      setUnreadCount(res.unread_count || 0);
    } catch {
      // ignore
    }
  }, [canRead]);

  const fetchList = useCallback(async () => {
    if (!canRead) return;
    setLoading(true);
    try {
      const res = await api.get<{ items: AnnouncementItem[]; unread_count: number }>(
        "/api/v1/announcements"
      );
      setItems(res.items || []);
      setUnreadCount(res.unread_count || 0);
    } catch {
      // ignore
    } finally {
      setLoading(false);
    }
  }, [canRead]);

  useEffect(() => {
    void fetchUnread();
    const timer = window.setInterval(() => void fetchUnread(), 60_000);
    return () => window.clearInterval(timer);
  }, [fetchUnread]);

  useEffect(() => {
    if (!open) return;
    void fetchList();
    const onDocDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (btnRef.current?.contains(target) || panelRef.current?.contains(target)) return;
      setOpen(false);
    };
    document.addEventListener("mousedown", onDocDown);
    return () => document.removeEventListener("mousedown", onDocDown);
  }, [open, fetchList]);

  const handleMarkRead = async (id: number) => {
    try {
      await api.post(`/api/v1/announcements/${id}/read`, {});
      setItems((prev) => prev.map((it) => (it.id === id ? { ...it, is_read: true } : it)));
      setUnreadCount((c) => Math.max(0, c - 1));
    } catch {
      // ignore
    }
  };

  const handleMarkAllRead = async () => {
    try {
      await api.post("/api/v1/announcements/read-all", {});
      setItems((prev) => prev.map((it) => ({ ...it, is_read: true })));
      setUnreadCount(0);
    } catch {
      // ignore
    }
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!title.trim() || !content.trim()) {
      showToast("请填写标题和正文内容", "warning");
      return;
    }
    setSubmitting(true);
    try {
      await api.post("/api/v1/announcements", {
        title: title.trim(),
        content: content.trim(),
        category,
        version: category === "changelog" ? version.trim() || null : null,
        is_pinned: isPinned,
      });
      showToast(category === "changelog" ? "版本更新日志已发布" : "站内公告已发布", "success");
      setTitle("");
      setContent("");
      setVersion("");
      setIsPinned(false);
      setComposeOpen(false);
      setTab(category);
      await fetchList();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "发布失败", "error");
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async (id: number) => {
    try {
      await api.delete(`/api/v1/announcements/${id}`);
      setItems((prev) => prev.filter((it) => it.id !== id));
      showToast("已删除", "success");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "删除失败", "error");
    }
  };

  const filtered = items.filter((it) => it.category === tab);

  if (!canRead) {
    return null;
  }

  return (
    <>
      <button
        ref={btnRef}
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="relative p-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)] text-[var(--text-secondary)] hover:text-[var(--text-main)] transition cursor-pointer"
        title="站内公告与版本更新日志"
      >
        <Megaphone className="w-4 h-4" />
        {unreadCount > 0 && (
          <span className="absolute -top-1 -right-1 min-w-[16px] h-4 px-1 rounded-full bg-rose-500 text-white text-[10px] font-bold flex items-center justify-center">
            {unreadCount > 99 ? "99+" : unreadCount}
          </span>
        )}
      </button>

      {open &&
        createPortal(
          <div
            ref={panelRef}
            className="fixed top-16 right-4 sm:right-20 z-[1000] w-[calc(100vw-2rem)] sm:w-[440px] max-h-[80vh] flex flex-col rounded-2xl border border-[var(--border-strong)] bg-[var(--modal-bg)] shadow-2xl overflow-hidden"
          >
            <div className="px-4 py-3 border-b border-[var(--border-subtle)] flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Megaphone className="w-4 h-4 text-[var(--accent-3)]" />
                <span className="text-sm font-bold text-[var(--text-main)]">公告与更新日志</span>
              </div>
              <div className="flex items-center gap-1.5">
                {canCreate && (
                  <button
                    type="button"
                    onClick={() => setComposeOpen((v) => !v)}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-lg theme-btn-primary text-[11px] font-semibold cursor-pointer"
                  >
                    <Plus className="w-3 h-3" />
                    发布
                  </button>
                )}
                {unreadCount > 0 && (
                  <button
                    type="button"
                    onClick={() => void handleMarkAllRead()}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                  >
                    <CheckCheck className="w-3 h-3" />
                    全部已读
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setOpen(false)}
                  className="p-1 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
            </div>

            {composeOpen && canCreate && (
              <form
                onSubmit={(e) => void handleCreate(e)}
                className="p-3.5 border-b border-[var(--border-subtle)] bg-[var(--surface)] space-y-2.5"
              >
                <div className="flex items-center gap-2">
                  <select
                    value={category}
                    onChange={(e) => setCategory(e.target.value as "announcement" | "changelog")}
                    className="px-2.5 py-1.5 rounded-lg theme-select text-xs"
                  >
                    <option value="announcement">系统公告</option>
                    <option value="changelog">版本更新日志</option>
                  </select>
                  {category === "changelog" && (
                    <input
                      type="text"
                      value={version}
                      onChange={(e) => setVersion(e.target.value)}
                      placeholder="版本号 如 v1.2.0"
                      className="w-32 px-2.5 py-1.5 rounded-lg theme-input text-xs font-mono"
                    />
                  )}
                  <label className="inline-flex items-center gap-1 text-xs text-[var(--text-secondary)] ml-auto cursor-pointer">
                    <input
                      type="checkbox"
                      checked={isPinned}
                      onChange={(e) => setIsPinned(e.target.checked)}
                      className="accent-[var(--accent-1)]"
                    />
                    置顶
                  </label>
                </div>
                <input
                  type="text"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="输入标题..."
                  className="w-full px-3 py-1.5 rounded-lg theme-input text-xs"
                />
                <textarea
                  value={content}
                  onChange={(e) => setContent(e.target.value)}
                  rows={3}
                  placeholder="输入公告或更新日志正文..."
                  className="w-full px-3 py-1.5 rounded-lg theme-input text-xs"
                />
                <div className="flex justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setComposeOpen(false)}
                    className="px-2.5 py-1 rounded-lg theme-btn-secondary text-xs cursor-pointer"
                  >
                    取消
                  </button>
                  <button
                    type="submit"
                    disabled={submitting}
                    className="px-3 py-1 rounded-lg theme-btn-primary text-xs font-semibold cursor-pointer disabled:opacity-60"
                  >
                    {submitting ? "发布中..." : "确认发布"}
                  </button>
                </div>
              </form>
            )}

            <div className="px-4 pt-2.5 flex items-center gap-2 border-b border-[var(--border-subtle)]">
              {[
                { id: "announcement" as const, label: "系统公告" },
                { id: "changelog" as const, label: "版本更新日志" },
              ].map((t) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setTab(t.id)}
                  className={`pb-2 px-1 text-xs font-semibold border-b-2 transition cursor-pointer ${
                    tab === t.id
                      ? "border-[var(--accent-1)] text-[var(--text-main)]"
                      : "border-transparent text-[var(--text-muted)] hover:text-[var(--text-secondary)]"
                  }`}
                >
                  {t.label}
                </button>
              ))}
            </div>

            <div className="flex-1 overflow-y-auto p-3 space-y-2.5">
              {loading ? (
                <div className="py-8 text-center text-xs text-[var(--text-muted)]">加载中...</div>
              ) : filtered.length === 0 ? (
                <div className="py-8 text-center text-xs text-[var(--text-muted)]">
                  暂无{tab === "changelog" ? "版本更新日志" : "系统公告"}
                </div>
              ) : (
                filtered.map((item) => (
                  <div
                    key={item.id}
                    onClick={() => {
                      if (!item.is_read) void handleMarkRead(item.id);
                    }}
                    className={`p-3 rounded-xl border transition space-y-1.5 cursor-pointer ${
                      item.is_read
                        ? "border-[var(--border-subtle)] bg-[var(--surface)]"
                        : "border-[var(--accent-1)]/40 bg-[var(--accent-1)]/5"
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex items-center gap-1.5 flex-wrap">
                        {!item.is_read && (
                          <span className="w-2 h-2 rounded-full bg-rose-500 shrink-0" />
                        )}
                        {item.is_pinned && (
                          <Pin className="w-3 h-3 text-amber-400 shrink-0" />
                        )}
                        {item.version && (
                          <span className="px-1.5 py-0.5 rounded bg-[var(--accent-1)]/15 text-[var(--accent-3)] text-[10px] font-mono font-semibold">
                            {item.version}
                          </span>
                        )}
                        <span className="text-xs font-bold text-[var(--text-main)]">
                          {item.title}
                        </span>
                      </div>
                      {canDelete && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleDelete(item.id);
                          }}
                          className="p-1 rounded text-[var(--text-muted)] hover:text-rose-400 cursor-pointer shrink-0"
                          title="删除"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      )}
                    </div>
                    <div className="text-xs text-[var(--text-secondary)] whitespace-pre-wrap leading-relaxed">
                      {item.content}
                    </div>
                    <div className="text-[10px] text-[var(--text-muted)]">
                      {formatDateTime(item.created_at)}
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>,
          document.body
        )}
    </>
  );
}
