import React from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Eye,
  EyeOff,
  HelpCircle,
  PauseCircle,
  Radio,
  RefreshCw,
  Tag,
  Trash2,
  XCircle,
} from "lucide-react";

type Variant = "emerald" | "amber" | "rose" | "slate" | "sky" | "crimson" | "violet";

const VARIANT_CLASSES: Record<Variant, string> = {
  emerald: "badge-emerald",
  amber: "badge-amber",
  rose: "badge-rose",
  slate: "badge-slate",
  sky: "badge-sky",
  crimson: "badge-crimson",
  violet: "badge-violet",
};

export function StatusBadge({
  variant = "slate",
  children,
  icon,
  title,
  className = "",
}: {
  variant?: Variant;
  children: React.ReactNode;
  icon?: React.ReactNode;
  title?: string;
  className?: string;
}) {
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-medium border whitespace-nowrap ${VARIANT_CLASSES[variant]} ${className}`}
    >
      {icon}
      {children}
    </span>
  );
}

export function LiveStatusBadge({
  status,
  pausedAuth = false,
}: {
  status: string;
  pausedAuth?: boolean;
}) {
  if (pausedAuth) {
    return (
      <StatusBadge variant="rose" icon={<PauseCircle className="w-3 h-3" />}>
        已暂停
      </StatusBadge>
    );
  }
  if (status === "live") {
    return (
      <StatusBadge variant="emerald" icon={<Radio className="w-3 h-3 animate-pulse" />}>
        直播中
      </StatusBadge>
    );
  }
  if (status === "offline") {
    return <StatusBadge variant="slate">未开播</StatusBadge>;
  }
  return (
    <StatusBadge variant="amber" icon={<HelpCircle className="w-3 h-3" />}>
      状态未知
    </StatusBadge>
  );
}

export function ProbeHealthBadge({ health }: { health: string }) {
  if (health === "error") {
    return (
      <StatusBadge variant="amber" icon={<AlertTriangle className="w-3 h-3" />}>
        探测异常（保留原态）
      </StatusBadge>
    );
  }
  return null;
}

export function RenameStatusBadge({ status }: { status: string; tier?: string | null }) {
  if (status === "success") {
    return (
      <StatusBadge variant="emerald" icon={<Tag className="w-3 h-3" />}>
        已打标
      </StatusBadge>
    );
  }
  if (status === "pending") {
    return (
      <StatusBadge variant="amber" icon={<RefreshCw className="w-3 h-3 animate-spin" />}>
        打标中
      </StatusBadge>
    );
  }
  if (status === "failed") {
    return (
      <StatusBadge variant="rose" icon={<XCircle className="w-3 h-3" />}>
        打标失败
      </StatusBadge>
    );
  }
  return <StatusBadge variant="slate">未打标</StatusBadge>;
}

export function VisibilityStatusBadge({ status }: { status: string }) {
  if (status === "deleted") {
    return (
      <StatusBadge variant="rose" icon={<Trash2 className="w-3 h-3" />}>
        已删除
      </StatusBadge>
    );
  }
  if (status === "hidden") {
    return (
      <StatusBadge variant="amber" icon={<EyeOff className="w-3 h-3" />}>
        已屏蔽/不可见
      </StatusBadge>
    );
  }
  if (status === "public") {
    return (
      <StatusBadge variant="emerald" icon={<Eye className="w-3 h-3" />}>
        公开可见
      </StatusBadge>
    );
  }
  return <StatusBadge variant="slate">未知</StatusBadge>;
}

export function OrderStatusBadge({ status, title }: { status: string; title?: string }) {
  switch (status) {
    case "completed":
      return (
        <StatusBadge variant="emerald" icon={<CheckCircle2 className="w-3 h-3" />} title={title}>
          已完成
        </StatusBadge>
      );
    case "processing":
    case "pending":
      return (
        <StatusBadge variant="sky" icon={<Clock className="w-3 h-3" />} title={title}>
          {status === "pending" ? "提交中" : "执行中"}
        </StatusBadge>
      );
    case "waiting_manual":
      return (
        <StatusBadge variant="amber" icon={<Clock className="w-3 h-3" />} title={title}>
          待人工确认图评
        </StatusBadge>
      );
    case "abnormal":
    case "failed":
      return (
        <StatusBadge variant="rose" icon={<XCircle className="w-3 h-3" />} title={title}>
          {status === "abnormal" ? "订单异常" : "下单失败"}
        </StatusBadge>
      );
    case "refunding":
      return (
        <StatusBadge variant="amber" title={title}>
          退单中
        </StatusBadge>
      );
    case "refunded":
      return (
        <StatusBadge variant="slate" title={title}>
          已退款
        </StatusBadge>
      );
    default:
      return (
        <StatusBadge variant="slate" title={title}>
          {status}
        </StatusBadge>
      );
  }
}
