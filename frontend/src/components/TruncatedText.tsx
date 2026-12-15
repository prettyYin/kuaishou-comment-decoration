import React, { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

interface TruncatedTextProps {
  text?: string | null;
  fallback?: string;
  className?: string;
  maxWidthClass?: string;
  alwaysShowTooltip?: boolean;
  as?: "span" | "div" | "h3" | "p";
}

export function TruncatedText({
  text,
  fallback = "—",
  className = "",
  maxWidthClass = "",
  alwaysShowTooltip = false,
  as: Tag = "span",
}: TruncatedTextProps) {
  const ref = useRef<HTMLElement | null>(null);
  const [hoverPos, setHoverPos] = useState<{ top: number; left: number; maxWidth: number } | null>(
    null
  );

  const displayText = text && text.trim() ? text : fallback;
  const hasRealText = Boolean(text && text.trim());

  const handleMouseEnter = useCallback(() => {
    if (!hasRealText || !ref.current) return;
    const el = ref.current;
    const isOverflowing =
      el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1;
    if (!alwaysShowTooltip && !isOverflowing) return;

    const rect = el.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const maxWidth = Math.min(440, vw - 24);
    let left = rect.left;
    if (left + maxWidth > vw - 12) {
      left = Math.max(12, vw - maxWidth - 12);
    }
    let top = rect.bottom + 6;
    if (top + 120 > vh) {
      top = Math.max(12, rect.top - 8);
    }
    setHoverPos({ top, left, maxWidth });
  }, [alwaysShowTooltip, hasRealText]);

  const handleMouseLeave = useCallback(() => {
    setHoverPos(null);
  }, []);

  useEffect(() => {
    if (!hoverPos) return;
    const hide = () => setHoverPos(null);
    window.addEventListener("scroll", hide, true);
    return () => window.removeEventListener("scroll", hide, true);
  }, [hoverPos]);

  return (
    <>
      <Tag
        ref={ref as React.RefObject<never>}
        onMouseEnter={handleMouseEnter}
        onMouseLeave={handleMouseLeave}
        className={`truncate ${maxWidthClass} ${className}`.trim()}
      >
        {displayText}
      </Tag>
      {hoverPos &&
        hasRealText &&
        createPortal(
          <div
            style={{
              position: "fixed",
              top: hoverPos.top,
              left: hoverPos.left,
              maxWidth: hoverPos.maxWidth,
            }}
            className="z-[140] pointer-events-none px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-main)] text-xs leading-relaxed shadow-2xl break-words whitespace-pre-wrap backdrop-blur-md"
          >
            {text}
          </div>,
          document.body
        )}
    </>
  );
}
