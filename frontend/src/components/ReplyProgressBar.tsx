import { useState } from "react";
import { MessageSquareReply, RefreshCw, RotateCcw } from "lucide-react";
import { PermissionGate } from "@/components/PermissionGate";
import { StatusBadge } from "@/components/StatusBadge";
import { useToast } from "@/components/Toast";
import { api } from "@/lib/api";
import { PERMS } from "@/lib/permissions";
import type { CommentReplyItem, PackagingOrder } from "@/types/api";

interface ReplyProgressBarProps {
  order: PackagingOrder;
  onOrderUpdated?: (updated: PackagingOrder) => void;
}

export function CommentReplyStatusPill({ item }: { item?: CommentReplyItem | null }) {
  if (!item) return null;
  switch (item.status) {
    case "replied":
      return (
        <span className="inline-flex items-center text-[10px] px-1.5 py-0.5 rounded border badge-emerald">
          已回复
        </span>
      );
    case "confirmed_hidden":
      return (
        <span
          className="inline-flex items-center text-[10px] px-1.5 py-0.5 rounded border badge-amber"
          title={item.error_message || "平台返回评论已隐藏"}
        >
          已确认社区隐藏
        </span>
      );
    case "suspected_hidden":
      return (
        <span
          className="inline-flex items-center text-[10px] px-1.5 py-0.5 rounded border border-[var(--border-subtle)] bg-[var(--surface-inset)] text-[var(--text-muted)]"
          title={item.error_message || "轮询结束未在视频评论区查到，已跳过"}
        >
          未查到
        </span>
      );
    case "failed":
      return (
        <span
          className="inline-flex items-center text-[10px] px-1.5 py-0.5 rounded border badge-rose"
          title={item.error_message || "回复失败"}
        >
          回复失败
        </span>
      );
    default:
      return (
        <span className="inline-flex items-center text-[10px] px-1.5 py-0.5 rounded border badge-sky">
          待匹配轮询
        </span>
      );
  }
}

export function ReplyProgressBar({ order, onOrderUpdated }: ReplyProgressBarProps) {
  const { showToast } = useToast();
  const [busy, setBusy] = useState(false);

  const presetCount = (order.comments_snapshot || []).filter(
    (c) => Boolean(c.reply_content && c.reply_content.trim())
  ).length;
  const task = order.reply_task;

  if (!task && presetCount === 0) {
    return null;
  }

  const handleAction = async (mode: "trigger" | "retry") => {
    setBusy(true);
    try {
      const updated = await api.post<PackagingOrder>(
        `/api/v1/packaging/orders/${order.id}/reply-task/${mode}`
      );
      showToast(mode === "retry" ? "已重新触发预设评论回复" : "已执行一轮评论查询与回复", "success");
      onOrderUpdated?.(updated);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "执行自动回复失败", "error");
    } finally {
      setBusy(false);
    }
  };

  if (!task) {
    if (order.status === "failed" || presetCount === 0) {
      return null;
    }
    const canManualTrigger =
      order.status === "processing" || order.status === "completed";
    if (order.auto_reply_enabled === false) {
      return (
        <div className="flex items-center justify-between gap-2 text-xs text-[var(--text-muted)] pt-1">
          <span className="inline-flex items-center gap-1.5">
            <MessageSquareReply className="w-3.5 h-3.5" />
            含 {presetCount} 条预设回复（未开启自动回复）
          </span>
          {canManualTrigger && (
            <PermissionGate perm={PERMS.ORDER_REPLY}>
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleAction("trigger")}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer disabled:opacity-50"
              >
                <RefreshCw className={`w-3 h-3 ${busy ? "animate-spin" : ""}`} />
                立即查评回复
              </button>
            </PermissionGate>
          )}
        </div>
      );
    }
    return (
      <div className="flex items-center justify-between gap-2 text-xs text-[var(--text-muted)] pt-1">
        <span className="inline-flex items-center gap-1.5">
          <MessageSquareReply className="w-3.5 h-3.5 text-[var(--accent-1)]" />
          已进入渐进轮询（10m/20m/60m，4小时内追踪），命中评论后自动回复（共 {presetCount} 条）
        </span>
        {canManualTrigger && (
          <PermissionGate perm={PERMS.ORDER_REPLY}>
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleAction("trigger")}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer disabled:opacity-50"
            >
              <RefreshCw className={`w-3 h-3 ${busy ? "animate-spin" : ""}`} />
              立即查评回复
            </button>
          </PermissionGate>
        )}
      </div>
    );
  }

  const isPolling = task.status === "pending" || task.status === "polling";

  // Pure text_comment order with 0 preset replies: show compact polling status while active
  if (task.total_count === 0) {
    if (!isPolling) {
      return null;
    }
    return (
      <div className="flex items-center justify-between gap-2 text-xs text-[var(--text-muted)] pt-1">
        <span className="inline-flex items-center gap-1.5">
          <RefreshCw className="w-3.5 h-3.5 text-[var(--accent-1)]" />
          文评落地轮询中 · 第 {task.poll_attempts}/{task.max_poll_attempts} 轮（4小时内追踪）
        </span>
        <PermissionGate perm={PERMS.ORDER_REPLY}>
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleAction("trigger")}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer disabled:opacity-50"
          >
            <RefreshCw className={`w-3 h-3 ${busy ? "animate-spin" : ""}`} />
            立即查评
          </button>
        </PermissionGate>
      </div>
    );
  }

  const total = Math.max(1, task.total_count);
  const repliedPct = Math.round((task.replied_count / total) * 100);
  const failedPct = Math.round((task.failed_count / total) * 100);

  const statusBadge =
    task.status === "completed" ? (
      <StatusBadge variant="emerald">已全部回复</StatusBadge>
    ) : task.status === "partial_hidden" ? null : task.status === "failed" ? (
      <StatusBadge variant="rose">回复异常</StatusBadge>
    ) : (
      <StatusBadge variant="sky">轮询回复中</StatusBadge>
    );

  const canRetry =
    task.suspected_hidden_count > 0 || task.failed_count > 0 || task.status === "failed";

  return (
    <div className="space-y-1.5 pt-1">
      <div className="flex items-center justify-between gap-2 flex-wrap text-xs">
        <div className="flex items-center gap-2 flex-wrap">
          <span className="inline-flex items-center gap-1 text-[var(--text-muted)]">
            <MessageSquareReply className="w-3.5 h-3.5 text-[var(--accent-1)]" />
            回复进度：已回复{" "}
            <strong className="text-[var(--tone-emerald-text)]">{task.replied_count}</strong>
            {task.failed_count > 0 && (
              <>
                {" "}
                / 失败{" "}
                <strong className="text-[var(--tone-rose-text)]">{task.failed_count}</strong>
              </>
            )}
            <span className="ml-0.5">/ 共 {task.total_count} 条</span>
          </span>
          {statusBadge}
          {isPolling && (
            <span className="text-[11px] text-[var(--text-muted)]">
              轮询 {task.poll_attempts}/{task.max_poll_attempts} 轮
            </span>
          )}
        </div>

        <PermissionGate perm={PERMS.ORDER_REPLY}>
          <div className="flex items-center gap-1.5">
            {isPolling && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleAction("trigger")}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer disabled:opacity-50"
              >
                <RefreshCw className={`w-3 h-3 ${busy ? "animate-spin" : ""}`} />
                立即查评回复
              </button>
            )}
            {canRetry && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleAction("retry")}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border badge-amber text-[11px] font-medium hover:brightness-105 cursor-pointer disabled:opacity-50"
              >
                <RotateCcw className={`w-3 h-3 ${busy ? "animate-spin" : ""}`} />
                重试未回复项
              </button>
            )}
          </div>
        </PermissionGate>
      </div>

      <div className="h-2 rounded-full bg-[var(--surface-inset)] border border-[var(--border-subtle)] overflow-hidden flex">
        {repliedPct > 0 && (
          <div
            className="h-full bg-emerald-500 transition-all duration-500"
            style={{ width: `${repliedPct}%` }}
          />
        )}
        {failedPct > 0 && (
          <div
            className="h-full bg-rose-500 transition-all duration-500"
            style={{ width: `${failedPct}%` }}
          />
        )}
      </div>

      {task.last_error && (
        <div className="text-[11px] text-[var(--tone-rose-text)]">
          最近提示：{task.last_error}
        </div>
      )}
    </div>
  );
}
