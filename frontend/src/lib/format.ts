export function formatDateTime(value?: string | null): string {
  if (!value) return "—";
  // Backend stores naive UTC timestamps (e.g. "2026-12-05T10:15:30") or ISO with Z
  const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(value);
  const iso = hasTz ? value : `${value}Z`;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function formatDuration(seconds?: number | null): string {
  if (seconds === undefined || seconds === null || seconds < 0) return "—";
  const hrs = Math.floor(seconds / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  const secs = Math.floor(seconds % 60);
  if (hrs > 0) return `${hrs}小时${mins}分${secs}秒`;
  if (mins > 0) return `${mins}分${secs}秒`;
  return `${secs}秒`;
}

export function elapsedSecondsSince(isoStart?: string | null, nowMs?: number): number | null {
  if (!isoStart) return null;
  const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(isoStart);
  const d = new Date(hasTz ? isoStart : `${isoStart}Z`);
  if (Number.isNaN(d.getTime())) return null;
  return Math.max(0, Math.floor(((nowMs ?? Date.now()) - d.getTime()) / 1000));
}

export function formatBalance(val?: string | number | null): string {
  if (val === undefined || val === null || val === "") return "—";
  const cleaned = typeof val === "string" ? val.replace(/,/g, "") : String(val);
  const num = Number(cleaned);
  if (Number.isNaN(num)) return String(val);
  return `¥${num.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
}

export const ORDER_CODE_LABELS: Record<number, string> = {
  0: "待处理 (0)",
  1: "处理中 (1)",
  2: "有异常 (2)",
  90: "已退款 (90)",
  91: "退单中 (91)",
  92: "已完成 (92)",
};

export const BUILTIN_PACKAGING_KINDS: Array<{
  value: string;
  label: string;
  requiresComments: boolean;
  reserved?: boolean;
}> = [
  { value: "text_comment", label: "文评", requiresComments: true },
  { value: "like", label: "点赞", requiresComments: false },
  { value: "favorite", label: "收藏", requiresComments: false },
  { value: "image_comment", label: "图评（预留）", requiresComments: true, reserved: true },
  { value: "share", label: "分享", requiresComments: false },
  { value: "view", label: "播放量", requiresComments: false },
];

export function getPackagingKindLabel(kind?: string | null, fallbackPackageType?: string): string {
  switch (kind) {
    case "text_comment":
      return "文评";
    case "like":
      return "点赞";
    case "favorite":
      return "收藏";
    case "image_comment":
      return "图评";
    case "share":
      return "分享";
    case "view":
      return "播放量";
    default:
      if (kind && kind.trim()) return kind.trim();
      return fallbackPackageType === "refined" ? "图评" : "文评";
  }
}

export function formatOrderErrorMessage(msg?: string | null): string {
  const text = (msg || "").trim();
  if (!text) return "";
  if (/timed out|timeout/i.test(text)) {
    return "嗨创下单响应超时（上游排队较慢，请先核对嗨创后台是否已生成订单后再决定是否重试）";
  }
  return text;
}
