import { useCallback, useEffect, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  CheckCircle2,
  Copy,
  Download,
  RefreshCw,
  Sparkles,
  Tag,
  X,
} from "lucide-react";
import { api, fetchAuthenticatedImageUrl, unwrapList } from "@/lib/api";
import {
  formatDateTime,
  formatOrderErrorMessage,
  getPackagingKindLabel,
  ORDER_CODE_LABELS,
} from "@/lib/format";
import { PERMS } from "@/lib/permissions";
import type {
  MaterialRecord,
  MaterialRenameResponse,
  PackagingOrder,
  PackagingOrderRetryMatchResponse,
} from "@/types/api";
import { AuthImage } from "@/components/AuthImage";
import { Modal } from "@/components/Modal";
import { PermissionGate } from "@/components/PermissionGate";
import { CommentReplyStatusPill, ReplyProgressBar } from "@/components/ReplyProgressBar";
import { OrderStatusBadge, RenameStatusBadge } from "@/components/StatusBadge";
import { useToast } from "@/components/Toast";
import { TruncatedText } from "@/components/TruncatedText";

interface OrderDetailDrawerProps {
  material: MaterialRecord | null;
  onClose: () => void;
  onMaterialUpdated: (updated?: MaterialRecord) => void;
}

export function OrderDetailDrawer({
  material,
  onClose,
  onMaterialUpdated,
}: OrderDetailDrawerProps) {
  const { showToast } = useToast();
  const [orders, setOrders] = useState<PackagingOrder[]>([]);
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [retryingTag, setRetryingTag] = useState(false);
  const [retryingOrderIds, setRetryingOrderIds] = useState<Set<number>>(() => new Set());
  const [lightboxImage, setLightboxImage] = useState<string | null>(null);
  const [downloadingImage, setDownloadingImage] = useState(false);

  const loadOrders = useCallback(async () => {
    if (!material) return;
    setLoading(true);
    try {
      const res = await api.get<PackagingOrder[] | { items: PackagingOrder[]; total: number }>(
        `/api/v1/materials/${encodeURIComponent(material.photo_id)}/orders`
      );
      setOrders(unwrapList(res).items);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "加载订单明细失败", "error");
    } finally {
      setLoading(false);
    }
  }, [material, showToast]);

  useEffect(() => {
    if (material) {
      void loadOrders();
    } else {
      setOrders([]);
    }
  }, [material, loadOrders]);

  const handleRetryFailedCommentOrder = async (order: PackagingOrder) => {
    setRetryingOrderIds((prev) => new Set(prev).add(order.id));
    try {
      const res = await api.post<PackagingOrderRetryMatchResponse>(
        `/api/v1/packaging/orders/${order.id}/retry-match`,
        {}
      );
      showToast(res.message, res.recovered ? "success" : "warning");
      setOrders((prev) => prev.map((o) => (o.id === res.order.id ? res.order : o)));
      if (res.recovered) {
        onMaterialUpdated();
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

  useEffect(() => {
    if (!material) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !lightboxImage) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [material, lightboxImage, onClose]);

  const handleSync = async () => {
    setSyncing(true);
    try {
      await api.post("/api/v1/packaging/orders/sync");
      showToast("已刷新包装订单最新进度", "success");
      await loadOrders();
      onMaterialUpdated();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "同步失败", "error");
    } finally {
      setSyncing(false);
    }
  };

  const handleConfirmRefined = async (orderId: number) => {
    setBusyId(orderId);
    try {
      await api.post(`/api/v1/packaging/orders/${orderId}/confirm-refined`);
      showToast("已确认图评完成并触发金牛打标「已包装」", "success");
      await loadOrders();
      onMaterialUpdated();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "确认失败", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleRetryTag = async () => {
    if (!material) return;
    setRetryingTag(true);
    try {
      const res = await api.post<MaterialRenameResponse>(
        `/api/v1/materials/${encodeURIComponent(material.photo_id)}/rename`
      );
      if (res.success) {
        showToast("已完成金牛素材打标「已包装」", "success");
      } else {
        showToast(res.rename_error || "金牛打标失败", "error");
      }
      onMaterialUpdated(res.material);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "打标重试失败", "error");
    } finally {
      setRetryingTag(false);
    }
  };

  const copyText = (txt?: string | null, label = "已复制到剪贴板") => {
    if (!txt) return;
    void navigator.clipboard.writeText(txt);
    showToast(label, "info");
  };

  const copyOrderComments = (order: PackagingOrder) => {
    const lines = (order.comments_snapshot || [])
      .map((c) => c.content.replace(/^\s*\d+[.、)）]\s*/, "").trim())
      .filter(Boolean);
    if (lines.length === 0) {
      showToast("暂无可复制的评论内容", "warning");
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

  return (
    <AnimatePresence>
      {material && (
        <motion.div
          key="order-drawer-backdrop"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          className="fixed inset-0 z-50 bg-[var(--backdrop-bg)] backdrop-blur-sm flex justify-end"
          onClick={onClose}
        >
          <motion.aside
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%" }}
            transition={{ type: "spring", stiffness: 320, damping: 32 }}
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-2xl h-full theme-drawer border-l flex flex-col shadow-2xl"
          >
            {/* Header */}
            <div className="px-6 py-5 border-b border-[var(--border-subtle)] flex items-start justify-between gap-4">
              <div className="min-w-0">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="inline-flex items-center gap-1.5 text-xs px-2 py-0.5 rounded bg-[var(--surface-alt)] border border-[var(--border-subtle)] text-[var(--accent-1)] font-mono">
                    <span>素材ID: {material.photo_id}</span>
                    <button
                      type="button"
                      onClick={() => copyText(material.photo_id, "素材ID已复制")}
                      className="text-[var(--text-muted)] hover:text-[var(--accent-1)] transition-colors cursor-pointer"
                      title="复制素材ID"
                    >
                      <Copy className="w-3 h-3" />
                    </button>
                  </span>
                  {material.brand_name && (
                    <span className="text-xs px-2 py-0.5 rounded-full border badge-violet font-medium">
                      {material.brand_name}
                    </span>
                  )}
                  {material.oauth_account_name && (
                    <span className="text-xs px-2 py-0.5 rounded-full border badge-sky">
                      {material.oauth_account_name}
                    </span>
                  )}
                  <RenameStatusBadge
                    status={material.rename_status}
                    tier={material.rename_tier_used}
                  />
                </div>
                <TruncatedText
                  as="h3"
                  text={material.photo_name || "未命名素材"}
                  className="text-lg font-bold text-[var(--text-main)] mt-2 block"
                />
                {material.short_url && (
                  <div className="flex items-center gap-2 mt-1 text-xs text-[var(--text-muted)]">
                    <span className="truncate max-w-md">{material.short_url}</span>
                    <button
                      type="button"
                      onClick={() => copyText(material.short_url)}
                      className="text-[var(--accent-1)] hover:text-[var(--text-main)] shrink-0 cursor-pointer"
                      title="复制短链"
                    >
                      <Copy className="w-3.5 h-3.5" />
                    </button>
                  </div>
                )}
              </div>
              <button
                type="button"
                onClick={onClose}
                className="w-8 h-8 rounded-full border border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)] flex items-center justify-center text-[var(--text-muted)] hover:text-[var(--text-main)] shrink-0 cursor-pointer"
                aria-label="关闭抽屉"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {/* Action Bar */}
            {(() => {
              const succCnt = orders.filter((o) => o.status === "completed").length;
              const failCnt = orders.filter((o) =>
                ["failed", "abnormal"].includes(o.status)
              ).length;
              const procCnt = orders.filter((o) =>
                ["pending", "processing", "waiting_manual", "refunding"].includes(o.status)
              ).length;
              const kindTotals: Record<string, number> = {};
              orders.forEach((o) => {
                if (!["failed", "refunded"].includes(o.status)) {
                  const k = o.packaging_kind || "text_comment";
                  kindTotals[k] = (kindTotals[k] || 0) + Number(o.order_num || 0);
                }
              });
              const kindEntries = Object.entries(kindTotals);
              return (
                <div className="px-6 py-3 border-b border-[var(--border-subtle)] bg-[var(--surface-alt)] flex items-center justify-between gap-3 flex-wrap">
                  <div className="text-xs text-[var(--text-muted)] flex items-center gap-2.5 flex-wrap">
                    <span>
                      累计包装 <span className="text-[var(--text-main)] font-semibold">{orders.length}</span> 次
                    </span>
                    <span className="text-[var(--tone-emerald-text)] font-medium">
                      成功 {succCnt} 次
                    </span>
                    {procCnt > 0 && (
                      <span className="text-[var(--tone-sky-text)] font-medium">
                        执行中 {procCnt} 次
                      </span>
                    )}
                    <span className="text-[var(--tone-rose-text)] font-medium">
                      失败 {failCnt} 次
                    </span>
                    {kindEntries.map(([k, n]) => (
                      <span
                        key={k}
                        className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] bg-[var(--surface)] text-[11px] text-[var(--text-main)]"
                      >
                        {getPackagingKindLabel(k)} {n}条
                      </span>
                    ))}
                    {material.rename_error && (
                      <TruncatedText
                        text={`打标备注: ${material.rename_error}`}
                        maxWidthClass="max-w-[260px]"
                        className="text-[var(--tone-rose-text)] inline-block align-bottom"
                      />
                    )}
                  </div>
              <div className="flex items-center gap-2">
                <PermissionGate perm={PERMS.ORDER_CREATE}>
                  <button
                    type="button"
                    onClick={handleSync}
                    disabled={syncing}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium theme-btn-secondary disabled:opacity-50 cursor-pointer"
                  >
                    <RefreshCw className={`w-3.5 h-3.5 ${syncing ? "animate-spin" : ""}`} />
                    同步状态
                  </button>
                </PermissionGate>
                <PermissionGate perm={PERMS.RENAME_EXECUTE}>
                  <button
                    type="button"
                    onClick={handleRetryTag}
                    disabled={retryingTag}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border badge-amber hover:brightness-105 disabled:opacity-50 cursor-pointer"
                  >
                    <Tag className="w-3.5 h-3.5" />
                    {retryingTag ? "打标中..." : "重试打标「已包装」"}
                  </button>
                </PermissionGate>
              </div>
            </div>
              );
            })()}

            {/* Order List */}
            <div className="flex-1 overflow-y-auto p-6 space-y-4">
              {loading ? (
                <div className="text-center py-12 text-sm text-[var(--text-muted)]">
                  加载订单历史中...
                </div>
              ) : orders.length === 0 ? (
                <div className="text-center py-12 text-sm text-[var(--text-muted)] border border-dashed border-[var(--border-subtle)] rounded-2xl">
                  该素材暂无包装订单记录
                </div>
              ) : (
                orders.map((order, idx) => {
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

                  return (
                    <div
                      key={order.id}
                      className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface)] p-4 space-y-3"
                    >
                      <div className="flex items-start justify-between gap-3 flex-wrap">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-xs font-semibold text-[var(--text-muted)]">
                            #{orders.length - idx}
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
                        <span className="text-xs font-mono text-[var(--text-muted)]">
                          单号: {order.yunyeka_order_id || order.customer_sn}
                        </span>
                      </div>

                      {/* Timestamps */}
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs text-[var(--text-muted)]">
                        <div>下单时间：{formatDateTime(order.created_at)}</div>
                        <div>
                          完成/确认时间：
                          {formatDateTime(order.completed_at || order.confirmed_at)}
                        </div>
                      </div>

                      {/* Comment Landing Progress Bar */}
                      {showProgressBar && (
                        <div className="space-y-1.5">
                          <div className="flex items-center justify-between text-xs">
                            <span className="text-[var(--text-muted)]">
                              落地进度：{completedNum} / {totalNum} 条
                            </span>
                            <span className="text-[var(--text-main)] font-medium">
                              {progressPct}%
                            </span>
                          </div>
                          <div className="h-2 rounded-full bg-[var(--surface-inset)] border border-[var(--border-subtle)] overflow-hidden">
                            <div
                              className="h-full rounded-full bg-gradient-to-r from-[var(--accent-1)] to-[var(--accent-3)] transition-all duration-500"
                              style={{ width: `${progressPct}%` }}
                            />
                          </div>
                        </div>
                      )}

                      <ReplyProgressBar
                        order={order}
                        onOrderUpdated={(upd) =>
                          setOrders((prev) => prev.map((o) => (o.id === upd.id ? upd : o)))
                        }
                      />

                      {order.error_message && (
                        <div className="text-xs badge-rose border rounded-lg px-3 py-2">
                          异常信息：{formatOrderErrorMessage(order.error_message)}
                        </div>
                      )}

                      {/* Immutable Comments Snapshot */}
                      {(order.comments_snapshot?.length || 0) > 0 && (
                      <div className="space-y-2">
                        <div className="flex items-center justify-between gap-2">
                          <div className="text-xs font-semibold text-[var(--text-muted)] flex items-center gap-1.5">
                            <Sparkles className="w-3.5 h-3.5 text-[var(--accent-1)]" />
                            本次提交评论快照（共 {order.comments_snapshot?.length || order.comment_count} 条）
                          </div>
                          <button
                            type="button"
                            onClick={() => copyOrderComments(order)}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-medium theme-btn-secondary cursor-pointer"
                          >
                            <Copy className="w-3 h-3" />
                            复制全部文案
                          </button>
                        </div>
                        <div className="max-h-48 overflow-y-auto space-y-2 pr-1">
                          {(order.comments_snapshot || []).map((c, cIdx) => (
                            <div
                              key={`${order.id}-c-${cIdx}`}
                              className="flex items-start gap-3 p-2.5 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-xs"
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
                                        (ri.comment_item_id != null && ri.comment_item_id === c.id) ||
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
                          ))}
                        </div>
                      </div>
                      )}

                      {/* Order Actions */}
                      <div className="flex items-center justify-end gap-2 pt-1">
                        {order.package_type === "refined" && order.status === "waiting_manual" && (
                          <PermissionGate perm={PERMS.ORDER_CREATE}>
                            <button
                              type="button"
                              onClick={() => handleConfirmRefined(order.id)}
                              disabled={busyId === order.id}
                              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border badge-emerald hover:brightness-105 disabled:opacity-50 cursor-pointer"
                            >
                              <CheckCircle2 className="w-3.5 h-3.5" />
                              {busyId === order.id ? "处理中..." : "确认图评完成"}
                            </button>
                          </PermissionGate>
                        )}
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </motion.aside>
        </motion.div>
      )}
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
    </AnimatePresence>
  );
}
