import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Edit3, KeyRound, QrCode, RefreshCw, Trash2, UserCheck } from "lucide-react";
import { useConfirm } from "@/components/ConfirmDialog";
import { GlassCard } from "@/components/GlassCard";
import { Modal } from "@/components/Modal";
import { PermissionGate } from "@/components/PermissionGate";
import { StatusBadge } from "@/components/StatusBadge";
import { useToast } from "@/components/Toast";
import { api, unwrapList } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { PERMS } from "@/lib/permissions";
import type {
  BrandTreeItem,
  CreatorAccount,
  KuaishouOAuthAccountItem,
  QrSessionPollResponse,
  QrSessionResponse,
} from "@/types/api";

interface CreatorAccountsPanelProps {
  brands?: BrandTreeItem[];
  oauthAccounts?: KuaishouOAuthAccountItem[];
}

export function CreatorAccountsPanel({
  brands: externalBrands,
  oauthAccounts: externalOAuthAccounts,
}: CreatorAccountsPanelProps) {
  const { showToast } = useToast();
  const confirm = useConfirm();

  const [accounts, setAccounts] = useState<CreatorAccount[]>([]);
  const [brands, setBrands] = useState<BrandTreeItem[]>(externalBrands || []);
  const [oauthAccounts, setOauthAccounts] = useState<KuaishouOAuthAccountItem[]>(
    externalOAuthAccounts || []
  );
  const [loading, setLoading] = useState(true);
  const [checkingId, setCheckingId] = useState<number | null>(null);

  // Cookie Modal
  const [cookieOpen, setCookieOpen] = useState(false);
  const [editingAccount, setEditingAccount] = useState<CreatorAccount | null>(null);
  const [cookieBrandId, setCookieBrandId] = useState<string>("");
  const [cookieOAuthId, setCookieOAuthId] = useState<string>("");
  const [cookieAdvId, setCookieAdvId] = useState<string>("");
  const [label, setLabel] = useState("");
  const [cookieText, setCookieText] = useState("");
  const [savingCookie, setSavingCookie] = useState(false);

  // QR Modal
  const [qrOpen, setQrOpen] = useState(false);
  const [qrTargetAccount, setQrTargetAccount] = useState<CreatorAccount | null>(null);
  const [qrBrandId, setQrBrandId] = useState<string>("");
  const [qrOAuthId, setQrOAuthId] = useState<string>("");
  const [qrLabel, setQrLabel] = useState("主创作者账号");
  const [qrSession, setQrSession] = useState<QrSessionResponse | null>(null);
  const [qrStatusText, setQrStatusText] = useState("点击下方按钮获取登录二维码");
  const [startingQr, setStartingQr] = useState(false);
  const pollTimerRef = useRef<number | null>(null);

  useEffect(() => {
    if (externalBrands) setBrands(externalBrands);
  }, [externalBrands]);

  useEffect(() => {
    if (externalOAuthAccounts) setOauthAccounts(externalOAuthAccounts);
  }, [externalOAuthAccounts]);

  const brandMap = useMemo(() => new Map(brands.map((b) => [b.id, b])), [brands]);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [accRes, brandRes, oauthRes] = await Promise.all([
        api.get<CreatorAccount[] | { items: CreatorAccount[]; total: number }>(
          "/api/v1/visibility/accounts"
        ),
        externalBrands
          ? Promise.resolve(externalBrands)
          : api
              .get<BrandTreeItem[] | { items: BrandTreeItem[]; total?: number }>(
                "/api/v1/brands/tree"
              )
              .catch(() => []),
        externalOAuthAccounts
          ? Promise.resolve(externalOAuthAccounts)
          : api
              .get<
                KuaishouOAuthAccountItem[] | { items: KuaishouOAuthAccountItem[]; total?: number }
              >("/api/v1/system/kuaishou-accounts")
              .catch(() => []),
      ]);
      setAccounts(unwrapList(accRes).items);
      if (!externalBrands) {
        setBrands(Array.isArray(brandRes) ? brandRes : unwrapList(brandRes).items);
      }
      if (!externalOAuthAccounts) {
        setOauthAccounts(Array.isArray(oauthRes) ? oauthRes : unwrapList(oauthRes).items);
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "加载创作者账号失败", "error");
    } finally {
      setLoading(false);
    }
  }, [externalBrands, externalOAuthAccounts, showToast]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    return () => stopPolling();
  }, [stopPolling]);

  const filteredModalOAuthAccounts = useMemo(() => {
    if (!cookieBrandId) return oauthAccounts;
    return oauthAccounts.filter(
      (o) =>
        o.brand_id === null || o.brand_id === undefined || String(o.brand_id) === cookieBrandId
    );
  }, [cookieBrandId, oauthAccounts]);

  const filteredQrOAuthAccounts = useMemo(() => {
    if (!qrBrandId) return oauthAccounts;
    return oauthAccounts.filter(
      (o) => o.brand_id === null || o.brand_id === undefined || String(o.brand_id) === qrBrandId
    );
  }, [oauthAccounts, qrBrandId]);

  const openCookieModal = (acc?: CreatorAccount) => {
    if (acc) {
      setEditingAccount(acc);
      setCookieBrandId(acc.brand_id ? String(acc.brand_id) : "");
      setCookieOAuthId(acc.oauth_account_id ? String(acc.oauth_account_id) : "");
      setCookieAdvId(acc.advertiser_id || "");
      setLabel(acc.label);
      setCookieText("");
    } else {
      setEditingAccount(null);
      setCookieBrandId(brands.length === 1 ? String(brands[0].id) : "");
      setCookieOAuthId("");
      setCookieAdvId("");
      setLabel("");
      setCookieText("");
    }
    setCookieOpen(true);
  };

  const openQrModal = (targetAcc: CreatorAccount | null = null) => {
    setQrTargetAccount(targetAcc);
    setQrBrandId(
      targetAcc?.brand_id
        ? String(targetAcc.brand_id)
        : brands.length === 1
          ? String(brands[0].id)
          : ""
    );
    setQrOAuthId(targetAcc?.oauth_account_id ? String(targetAcc.oauth_account_id) : "");
    if (targetAcc) {
      setQrLabel(targetAcc.label);
    }
    setQrSession(null);
    setQrStatusText("点击下方按钮获取登录二维码");
    setQrOpen(true);
    if (targetAcc) {
      void handleStartQr(targetAcc);
    }
  };

  const closeQrModal = () => {
    stopPolling();
    setQrOpen(false);
    setQrTargetAccount(null);
    setQrSession(null);
  };

  const handleSaveCookie = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!label.trim()) {
      showToast("请填写账号备注名称", "warning");
      return;
    }
    if (!editingAccount && !cookieText.trim()) {
      showToast("请填写 Cookie 内容", "warning");
      return;
    }
    setSavingCookie(true);
    try {
      const payload: Record<string, unknown> = {
        brand_id: cookieBrandId ? Number(cookieBrandId) : undefined,
        oauth_account_id: cookieOAuthId ? Number(cookieOAuthId) : null,
        advertiser_id: cookieAdvId.trim() || null,
        label: label.trim(),
      };
      if (cookieText.trim()) {
        payload.cookies = cookieText.trim();
      }
      if (editingAccount) {
        await api.put(`/api/v1/visibility/accounts/${editingAccount.id}`, payload);
        showToast("快手创作者账号已更新", "success");
      } else {
        await api.post("/api/v1/visibility/accounts", payload);
        showToast("快手创作者账号已加密绑定", "success");
      }
      setCookieOpen(false);
      setEditingAccount(null);
      setCookieText("");
      await loadData();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存失败", "error");
    } finally {
      setSavingCookie(false);
    }
  };

  const handleStartQr = async (overrideTarget: CreatorAccount | null = qrTargetAccount) => {
    stopPolling();
    setStartingQr(true);
    setQrStatusText("正在获取登录二维码...");
    try {
      const session = await api.post<QrSessionResponse>(
        "/api/v1/visibility/accounts/qr-session",
        {
          ...(overrideTarget
            ? {
                target_account_id: overrideTarget.id,
                label: overrideTarget.label,
              }
            : {
                brand_id: qrBrandId ? Number(qrBrandId) : undefined,
                oauth_account_id: qrOAuthId ? Number(qrOAuthId) : undefined,
                label: qrLabel.trim() || "快手创作者号",
              }),
        }
      );
      setQrSession(session);
      setQrStatusText("请使用快手 App 扫码并确认登录...");

      pollTimerRef.current = window.setInterval(async () => {
        try {
          const poll = await api.get<QrSessionPollResponse>(
            `/api/v1/visibility/accounts/qr-session/${encodeURIComponent(session.session_id)}`
          );
          if (poll.status === "scanned") {
            setQrStatusText("已扫码，请在手机端确认登录...");
          } else if (poll.status === "success") {
            stopPolling();
            showToast(
              overrideTarget
                ? `重新扫码续登成功：${overrideTarget.label}`
                : "扫码登录成功，创作者账号已绑定",
              "success"
            );
            setQrOpen(false);
            setQrTargetAccount(null);
            setQrSession(null);
            await loadData();
          } else if (poll.status === "expired" || poll.status === "failed") {
            stopPolling();
            setQrStatusText(poll.message || "二维码已过期或登录失败，请重新获取");
          }
        } catch {
          // ignore transient poll error
        }
      }, 2000);
    } catch (err) {
      setQrStatusText(err instanceof Error ? err.message : "获取登录二维码失败");
      showToast(err instanceof Error ? err.message : "获取登录二维码失败", "error");
    } finally {
      setStartingQr(false);
    }
  };

  const handleCheckLiveness = async (id: number) => {
    setCheckingId(id);
    try {
      const updated = await api.post<CreatorAccount>(`/api/v1/visibility/accounts/${id}/check`);
      showToast(
        updated.status === "active" ? "账号登录态有效" : "账号登录态已失效，请重新登录或更新 Cookie",
        updated.status === "active" ? "success" : "warning"
      );
      await loadData();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "测活失败", "error");
    } finally {
      setCheckingId(null);
    }
  };

  const handleDeleteAccount = async (acc: CreatorAccount) => {
    const ok = await confirm({
      title: "移除创作者账号",
      message: `确定移除快手创作者账号「${acc.label}」吗？`,
      confirmText: "确认移除",
      tone: "danger",
    });
    if (!ok) return;
    try {
      await api.delete(`/api/v1/visibility/accounts/${acc.id}`);
      showToast("已移除创作者账号", "success");
      await loadData();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "移除失败", "error");
    }
  };

  return (
    <GlassCard className="p-5 space-y-4">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h2 className="text-base font-bold text-[var(--text-main)] flex items-center gap-2">
            <UserCheck className="w-4 h-4 text-[var(--tone-emerald-text)]" />
            快手创作者账号 ({accounts.length})
          </h2>
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          <PermissionGate perm={PERMS.SYS_CREATOR_CREATE}>
            <button
              type="button"
              onClick={() => openCookieModal()}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl theme-btn-secondary text-xs cursor-pointer"
            >
              <KeyRound className="w-3.5 h-3.5 text-[var(--accent-3)]" />
              粘贴 Cookie
            </button>
            <button
              type="button"
              onClick={() => openQrModal(null)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer"
            >
              <QrCode className="w-3.5 h-3.5" />
              扫码登录
            </button>
          </PermissionGate>
        </div>
      </div>

      {loading && accounts.length === 0 ? (
        <div className="text-xs text-[var(--text-muted)] py-6 text-center">加载创作者账号中...</div>
      ) : accounts.length === 0 ? (
        <div className="text-xs text-[var(--text-muted)] py-6 text-center border border-dashed border-[var(--border-subtle)] rounded-xl">
          尚未绑定快手创作者账号，点击右上角「扫码登录」或「粘贴 Cookie」添加
        </div>
      ) : (
        <div className="space-y-2 max-h-[320px] overflow-y-auto pr-1">
          {accounts.map((acc) => {
            const brandInfo = acc.brand_id ? brandMap.get(acc.brand_id) : undefined;
            const brandLabel = acc.brand_name || brandInfo?.name;
            return (
              <div
                key={acc.id}
                className="flex items-center justify-between gap-3 p-3 rounded-xl bg-[var(--surface-alt)] border border-[var(--border-subtle)]"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <span className="text-xs font-semibold text-[var(--text-main)] truncate">
                      {acc.label}
                    </span>
                    {brandLabel && (
                      <span className="inline-flex items-center gap-1 text-[10px] px-1.5 py-0.5 rounded-full border badge-violet font-medium">
                        <span
                          className="w-1.5 h-1.5 rounded-full shrink-0"
                          style={{ backgroundColor: brandInfo?.accent_color || "var(--accent-1)" }}
                        />
                        {brandLabel}
                      </span>
                    )}
                    <StatusBadge
                      variant={
                        acc.status === "active"
                          ? "emerald"
                          : acc.status === "expired"
                          ? "crimson"
                          : "slate"
                      }
                    >
                      {acc.status === "active"
                        ? "登录态有效"
                        : acc.status === "expired"
                        ? "已失效"
                        : "未检测"}
                    </StatusBadge>
                  </div>
                  <div className="text-[11px] text-[var(--text-muted)] mt-1 truncate">
                    {acc.nickname ? `${acc.nickname} · ` : ""}
                    UID: {acc.kuaishou_uid || "—"}
                    {acc.oauth_account_name || acc.advertiser_id
                      ? ` · 金牛：${acc.oauth_account_name || acc.advertiser_id}`
                      : " · 未关联金牛账户"}
                    {acc.last_checked_at ? ` · 检测 ${formatDateTime(acc.last_checked_at)}` : ""}
                  </div>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <PermissionGate perm={PERMS.SYS_CREATOR_RELOGIN}>
                    <button
                      type="button"
                      onClick={() => openQrModal(acc)}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                    >
                      <QrCode className="w-3 h-3 text-[var(--accent-1)]" />
                      重新扫码
                    </button>
                  </PermissionGate>
                  <PermissionGate perm={PERMS.SYS_CREATOR_UPDATE}>
                    <button
                      type="button"
                      onClick={() => openCookieModal(acc)}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                    >
                      <Edit3 className="w-3 h-3" />
                      编辑
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleCheckLiveness(acc.id)}
                      disabled={checkingId === acc.id}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer disabled:opacity-60"
                    >
                      <RefreshCw className={`w-3 h-3 ${checkingId === acc.id ? "animate-spin" : ""}`} />
                      {checkingId === acc.id ? "检测中" : "测活"}
                    </button>
                  </PermissionGate>
                  <PermissionGate perm={PERMS.SYS_CREATOR_DELETE}>
                    <button
                      type="button"
                      onClick={() => void handleDeleteAccount(acc)}
                      className="p-1 rounded-lg text-[var(--text-muted)] hover:text-rose-400 hover:bg-rose-500/10 cursor-pointer"
                      title="移除"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </PermissionGate>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Cookie Bind / Edit Modal */}
      <Modal
        open={cookieOpen}
        onClose={() => {
          setCookieOpen(false);
          setEditingAccount(null);
        }}
        title={editingAccount ? `编辑创作者账号：${editingAccount.label}` : "粘贴 Cookie 绑定创作者账号"}
      >
        <form onSubmit={handleSaveCookie} className="space-y-4">
          {brands.length > 0 && (
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">所属品牌</label>
              <select
                value={cookieBrandId}
                onChange={(e) => {
                  setCookieBrandId(e.target.value);
                  setCookieOAuthId("");
                  setCookieAdvId("");
                }}
                className="w-full px-3.5 py-2 rounded-xl theme-select text-sm"
              >
                <option value="">默认首个启用品牌（或选择品牌）</option>
                {brands.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.name}
                  </option>
                ))}
              </select>
            </div>
          )}

          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              关联磁力金牛账户（用于拉取视频库与同步主页）
            </label>
            <select
              value={cookieOAuthId}
              onChange={(e) => {
                const val = e.target.value;
                setCookieOAuthId(val);
                const found = oauthAccounts.find((o) => String(o.id) === val);
                if (found?.primary_advertiser_id) {
                  setCookieAdvId(found.primary_advertiser_id);
                }
              }}
              className="w-full px-3.5 py-2 rounded-xl theme-select text-sm"
            >
              <option value="">暂不关联</option>
              {filteredModalOAuthAccounts.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.account_name}
                  {o.primary_advertiser_id ? ` (${o.primary_advertiser_id})` : ""}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              指定广告主 ID（选填，默认使用关联金牛账户的主广告主）
            </label>
            <input
              type="text"
              value={cookieAdvId}
              onChange={(e) => setCookieAdvId(e.target.value)}
              placeholder="如：33887073"
              className="w-full px-3.5 py-2 rounded-xl theme-input text-sm font-mono"
            />
          </div>

          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">账号备注名称 *</label>
            <input
              type="text"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="如：三资堂旗舰店创作者号"
              className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
            />
          </div>

          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              Cookie 字符串或 JSON 列表 {editingAccount ? "（留空则保持原 Cookie 不变）" : "*"}
            </label>
            <textarea
              rows={5}
              value={cookieText}
              onChange={(e) => setCookieText(e.target.value)}
              placeholder="粘贴从 cp.kuaishou.com 复制的 Cookie..."
              className="w-full px-3.5 py-2 rounded-xl theme-input text-xs font-mono"
            />
          </div>

          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => {
                setCookieOpen(false);
                setEditingAccount(null);
              }}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={savingCookie}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold cursor-pointer disabled:opacity-60"
            >
              {savingCookie ? "校验并保存..." : editingAccount ? "保存修改" : "确认绑定"}
            </button>
          </div>
        </form>
      </Modal>

      {/* QR Scan Modal */}
      <Modal
        open={qrOpen}
        onClose={closeQrModal}
        title={qrTargetAccount ? `重新扫码续登：${qrTargetAccount.label}` : "扫描二维码登录"}
      >
        <div className="space-y-4">
          {!qrTargetAccount && brands.length > 0 && (
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">所属品牌</label>
              <select
                value={qrBrandId}
                onChange={(e) => {
                  setQrBrandId(e.target.value);
                  setQrOAuthId("");
                }}
                className="w-full px-3.5 py-2 rounded-xl theme-select text-sm"
              >
                <option value="">默认首个启用品牌（或选择品牌）</option>
                {brands.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.name}
                  </option>
                ))}
              </select>
            </div>
          )}

          {!qrTargetAccount && (
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                关联磁力金牛账户（选填）
              </label>
              <select
                value={qrOAuthId}
                onChange={(e) => setQrOAuthId(e.target.value)}
                className="w-full px-3.5 py-2 rounded-xl theme-select text-sm"
              >
                <option value="">暂不关联</option>
                {filteredQrOAuthAccounts.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.account_name}
                    {o.primary_advertiser_id ? ` (${o.primary_advertiser_id})` : ""}
                  </option>
                ))}
              </select>
            </div>
          )}

          {!qrTargetAccount && (
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">账号备注名称</label>
              <input
                type="text"
                value={qrLabel}
                onChange={(e) => setQrLabel(e.target.value)}
                className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
              />
            </div>
          )}

          <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-6 flex flex-col items-center justify-center gap-4">
            {qrSession?.qr_base64 ? (
              <img
                src={
                  qrSession.qr_base64.startsWith("data:")
                    ? qrSession.qr_base64
                    : `data:image/png;base64,${qrSession.qr_base64}`
                }
                alt="快手创作者平台登录二维码"
                className="w-52 h-52 rounded-xl bg-white p-2 object-contain border border-[var(--border-subtle)]"
              />
            ) : (
              <div className="w-44 h-44 rounded-xl border border-dashed border-[var(--border-strong)] flex items-center justify-center text-[var(--text-muted)]">
                <QrCode className="w-12 h-12 opacity-40" />
              </div>
            )}
            <div className="text-xs text-center text-[var(--accent-3)] font-medium">
              {qrStatusText}
            </div>
          </div>

          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={closeQrModal}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              关闭
            </button>
            <button
              type="button"
              onClick={() => void handleStartQr()}
              disabled={startingQr}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold cursor-pointer disabled:opacity-60"
            >
              {startingQr
                ? "正在获取二维码..."
                : qrSession
                ? "刷新二维码"
                : "生成登录二维码"}
            </button>
          </div>
        </div>
      </Modal>
    </GlassCard>
  );
}
