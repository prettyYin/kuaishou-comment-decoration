import { useEffect, useState } from "react";
import { API_BASE, getStoredToken } from "@/lib/api";

export type AvatarSize = "xs" | "sm" | "md" | "lg" | "xl";

const SIZE_CLASSES: Record<AvatarSize, string> = {
  xs: "w-6 h-6 text-[9px] leading-none tracking-tighter",
  sm: "w-8 h-8 text-[11px] leading-none tracking-tight",
  md: "w-10 h-10 text-xs leading-none tracking-tight",
  lg: "w-12 h-12 text-sm leading-none",
  xl: "w-20 h-20 text-xl leading-none",
};

const FEISHU_AVATAR_PALETTES = [
  "from-[#3370FF] to-[#245BDB]", // 飞书蓝
  "from-[#4E6EF2] to-[#3B52D9]", // 靛蓝
  "from-[#00B42A] to-[#009A29]", // 翡翠绿
  "from-[#00A6A0] to-[#008580]", // 青碧
  "from-[#722ED1] to-[#531DAB]", // 紫罗兰
  "from-[#D91AD9] to-[#B010B0]", // 洋红
  "from-[#F53F3F] to-[#CB2634]", // 珊瑚红
  "from-[#EB6100] to-[#C84E00]", // 暖橙
  "from-[#C97A00] to-[#A66300]", // 琥珀金棕
  "from-[#165DFF] to-[#0E42D2]", // 钴蓝
] as const;

export function pickAvatarPalette(seed?: string | null): string {
  const s = (seed || "").trim();
  if (!s) return FEISHU_AVATAR_PALETTES[0];
  let hash = 5381;
  for (let i = 0; i < s.length; i += 1) {
    hash = ((hash << 5) + hash + s.charCodeAt(i)) >>> 0;
  }
  return FEISHU_AVATAR_PALETTES[hash % FEISHU_AVATAR_PALETTES.length];
}

export function extractAvatarText(name?: string | null): string {
  const trimmed = (name || "").trim();
  if (!trimmed) return "?";
  const cjkChars = trimmed.match(/[\u4e00-\u9fff]/g);
  if (cjkChars && cjkChars.length > 0) {
    return cjkChars.slice(-2).join("");
  }
  const compact = trimmed.replace(/\s+/g, "");
  return compact.slice(0, 2).toUpperCase() || "?";
}

interface UserAvatarProps {
  avatarUrl?: string | null;
  name?: string | null;
  size?: AvatarSize;
  className?: string;
}

export function UserAvatar({
  avatarUrl,
  name,
  size = "sm",
  className = "",
}: UserAvatarProps) {
  const [imgFailed, setImgFailed] = useState(false);

  useEffect(() => {
    setImgFailed(false);
  }, [avatarUrl]);

  const avatarText = extractAvatarText(name);
  const paletteClass = pickAvatarPalette(name);
  const sizeClass = SIZE_CLASSES[size];

  let resolvedUrl: string | null = null;
  if (avatarUrl && !imgFailed) {
    const token = getStoredToken();
    const full = avatarUrl.startsWith("http")
      ? avatarUrl
      : `${API_BASE}${avatarUrl.startsWith("/") ? avatarUrl : `/${avatarUrl}`}`;
    if (token) {
      resolvedUrl = `${full}${full.includes("?") ? "&" : "?"}token=${encodeURIComponent(token)}`;
    } else {
      resolvedUrl = full;
    }
  }

  return (
    <div
      className={`relative rounded-full overflow-hidden shrink-0 flex items-center justify-center font-bold select-none bg-gradient-to-br ${paletteClass} text-white shadow-sm ring-1 ring-[var(--border-subtle)] ${sizeClass} ${className}`}
    >
      {resolvedUrl ? (
        <img
          src={resolvedUrl}
          alt={name || "用户头像"}
          className="w-full h-full object-cover"
          onError={() => setImgFailed(true)}
        />
      ) : (
        <span>{avatarText}</span>
      )}
    </div>
  );
}
