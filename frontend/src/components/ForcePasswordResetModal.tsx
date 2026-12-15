import React, { useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { AlertTriangle, ShieldAlert, X } from "lucide-react";
import { PasswordInput } from "@/components/PasswordInput";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { evaluatePasswordStrength } from "@/lib/passwordStrength";

export function ForcePasswordResetModal() {
  const { user, changePassword, dismissPasswordReset, refreshUser } = useAuth();
  const { showToast } = useToast();

  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [dismissing, setDismissing] = useState(false);

  const strength = useMemo(() => evaluatePasswordStrength(newPassword), [newPassword]);

  const strengthColorClass =
    strength.level === "strong"
      ? "text-[var(--tone-emerald-text)] border-[var(--badge-emerald-border)] bg-[var(--badge-emerald-bg)]"
      : strength.level === "medium"
      ? "text-[var(--tone-amber-text)] border-[var(--badge-amber-border)] bg-[var(--badge-amber-bg)]"
      : "text-[var(--tone-rose-text)] border-[var(--badge-rose-border)] bg-[var(--badge-rose-bg)]";

  const strengthBarWidth =
    !newPassword
      ? "0%"
      : strength.level === "strong"
      ? "100%"
      : strength.level === "medium"
      ? "66%"
      : "33%";

  const strengthBarColor =
    strength.level === "strong"
      ? "bg-emerald-500"
      : strength.level === "medium"
      ? "bg-amber-500"
      : "bg-rose-500";

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newPassword) {
      setError("请输入新密码");
      return;
    }
    if (!strength.isAcceptable) {
      setError("密码强度为「简单」，需达到「中等」及以上（至少8位且包含大小写字母、数字、特殊字符中的两类）");
      return;
    }
    if (newPassword !== confirmPassword) {
      setError("两次输入的新密码不一致");
      return;
    }

    setError(null);
    setSubmitting(true);
    try {
      await changePassword(newPassword);
      await refreshUser();
      showToast("密码已重置，欢迎进入系统", "success");
    } catch (err) {
      setError(err instanceof Error ? err.message : "密码重置失败，请重试");
    } finally {
      setSubmitting(false);
    }
  };

  const handleDismiss = async () => {
    setError(null);
    setDismissing(true);
    try {
      await dismissPasswordReset();
      showToast("已保持当前密码，后续可在右上角菜单随时修改", "info");
    } catch (err) {
      setError(err instanceof Error ? err.message : "操作失败，请重试");
    } finally {
      setDismissing(false);
    }
  };

  const modalContent = (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="force-reset-title"
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-[var(--backdrop-bg)] backdrop-blur-md"
    >
      <div className="w-full max-w-md rounded-2xl theme-modal shadow-2xl overflow-hidden">
        <div className="px-6 py-4 border-b border-[var(--border-subtle)] flex items-start justify-between gap-3">
          <div className="flex items-start gap-3">
            <div className="w-9 h-9 rounded-xl bg-[var(--badge-amber-bg)] border border-[var(--badge-amber-border)] flex items-center justify-center shrink-0 mt-0.5">
              <ShieldAlert className="w-5 h-5 text-[var(--tone-amber-text)]" />
            </div>
            <div>
              <h3 id="force-reset-title" className="text-lg font-bold text-[var(--text-main)]">
                首次登录安全建议
              </h3>
              <p className="text-xs text-[var(--text-muted)] mt-0.5">
                建议修改默认密码以保障账号「{user?.display_name || user?.username}」安全，也可取消保持当前密码
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={handleDismiss}
            disabled={dismissing || submitting}
            title="取消并保持当前密码"
            className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)] transition cursor-pointer disabled:opacity-50"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="p-6 space-y-4">
          <div>
            <label className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
              新密码 *
            </label>
            <PasswordInput
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              autoComplete="new-password"
              placeholder="请输入新密码（至少8位，含两类以上字符）"
              inputClassName="px-3.5 py-2.5 rounded-xl theme-input text-sm"
            />
          </div>

          {/* Live Password Strength Meter */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-xs">
              <span className="text-[var(--text-muted)]">密码强度：</span>
              <span
                className={`inline-flex items-center px-2 py-0.5 rounded-full border text-[11px] font-semibold ${strengthColorClass}`}
              >
                {strength.label}
              </span>
            </div>
            <div className="h-1.5 w-full rounded-full bg-[var(--surface-inset)] overflow-hidden">
              <div
                className={`h-full transition-all duration-200 ${strengthBarColor}`}
                style={{ width: strengthBarWidth }}
              />
            </div>
            <p className="text-[11px] text-[var(--text-muted)]">
              要求达到「中等」及以上（至少8位，包含大写字母、小写字母、数字、特殊字符中的至少两类）
            </p>
          </div>

          <div>
            <label className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
              确认新密码 *
            </label>
            <PasswordInput
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              autoComplete="new-password"
              placeholder="请再次输入新密码"
              inputClassName="px-3.5 py-2.5 rounded-xl theme-input text-sm"
            />
          </div>

          {confirmPassword && newPassword !== confirmPassword && (
            <p className="text-[11px] text-[var(--tone-rose-text)]">
              两次输入的新密码不一致
            </p>
          )}

          {error && (
            <div className="rounded-xl border badge-rose px-3.5 py-2.5 text-xs flex items-start gap-2">
              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          <div className="flex items-center justify-end gap-3 pt-2">
            <button
              type="button"
              onClick={handleDismiss}
              disabled={dismissing || submitting}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-xs font-medium cursor-pointer disabled:opacity-50"
            >
              {dismissing ? "处理中..." : "取消（保持当前密码）"}
            </button>
            <button
              type="submit"
              disabled={submitting || dismissing}
              className="px-5 py-2.5 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-50 cursor-pointer"
            >
              {submitting ? "提交中..." : "确认修改密码"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );

  if (typeof document !== "undefined") {
    return createPortal(modalContent, document.body);
  }
  return modalContent;
}
