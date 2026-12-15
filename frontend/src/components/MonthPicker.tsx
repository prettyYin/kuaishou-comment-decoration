import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Calendar, ChevronLeft, ChevronRight, X } from "lucide-react";

interface MonthPickerProps {
  value: string; // "YYYY-MM" or ""
  onChange: (month: string) => void;
  placeholder?: string;
  prefix?: string;
  className?: string;
}

function formatYM(year: number, month1Based: number): string {
  return `${year}-${String(month1Based).padStart(2, "0")}`;
}

export function MonthPicker({
  value,
  onChange,
  placeholder = "全部月份",
  prefix,
  className = "",
}: MonthPickerProps) {
  const now = useMemo(() => new Date(), []);
  const currentYear = now.getFullYear();
  const currentMonth = now.getMonth() + 1;

  const [open, setOpen] = useState(false);
  const [viewYear, setViewYear] = useState<number>(() => {
    const m = /^(\d{4})-(\d{2})$/.exec(value);
    return m ? Number(m[1]) : currentYear;
  });
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);

  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const m = /^(\d{4})-(\d{2})$/.exec(value);
    if (m) {
      setViewYear(Number(m[1]));
    }
  }, [value]);

  const updatePos = () => {
    const btn = triggerRef.current;
    if (!btn) return;
    const rect = btn.getBoundingClientRect();
    const popWidth = 256;
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - popWidth - 8));
    const top = Math.min(rect.bottom + 8, window.innerHeight - 280);
    setPos({ top, left });
  };

  useEffect(() => {
    if (!open) return;
    updatePos();
    const onDocClick = (e: MouseEvent) => {
      const target = e.target as Node;
      if (
        triggerRef.current?.contains(target) ||
        popoverRef.current?.contains(target)
      ) {
        return;
      }
      setOpen(false);
    };
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    const onResizeOrScroll = () => updatePos();
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onEsc);
    window.addEventListener("resize", onResizeOrScroll);
    window.addEventListener("scroll", onResizeOrScroll, true);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onEsc);
      window.removeEventListener("resize", onResizeOrScroll);
      window.removeEventListener("scroll", onResizeOrScroll, true);
    };
  }, [open]);

  const selectMonth = (y: number, m: number) => {
    onChange(formatYM(y, m));
    setOpen(false);
  };

  const applyThisMonth = () => {
    selectMonth(currentYear, currentMonth);
  };

  const applyLastMonth = () => {
    const d = new Date(currentYear, currentMonth - 2, 1);
    selectMonth(d.getFullYear(), d.getMonth() + 1);
  };

  const clearValue = (e?: React.MouseEvent) => {
    if (e) {
      e.stopPropagation();
    }
    onChange("");
    setOpen(false);
  };

  const displayLabel = value ? (prefix ? `${prefix}：${value}` : value) : placeholder;

  return (
    <div className={`relative ${className}`}>
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setOpen((v) => !v)}
        className={`w-full inline-flex items-center justify-between gap-2 px-3 py-2 rounded-xl border text-sm transition-colors cursor-pointer ${
          open
            ? "border-[var(--accent-1)] bg-[var(--input-bg)]"
            : "border-[var(--border-subtle)] bg-[var(--input-bg)] hover:border-[var(--border-strong)]"
        }`}
      >
        <span className="inline-flex items-center gap-2 min-w-0">
          <Calendar className="w-4 h-4 text-[var(--accent-1)] shrink-0" />
          <span
            className={`truncate ${
              value ? "text-[var(--text-main)] font-medium" : "text-[var(--text-secondary)]"
            }`}
          >
            {displayLabel}
          </span>
        </span>
        {value && (
          <span
            role="button"
            tabIndex={0}
            aria-label="清空月份"
            onClick={clearValue}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                clearValue();
              }
            }}
            className="p-0.5 rounded hover:bg-[var(--surface-hover)] text-[var(--text-muted)] hover:text-[var(--text-main)] shrink-0"
          >
            <X className="w-3.5 h-3.5" />
          </span>
        )}
      </button>

      {open &&
        pos &&
        createPortal(
          <div
            ref={popoverRef}
            style={{ top: pos.top, left: pos.left }}
            className="fixed z-[200] w-64 rounded-2xl border border-[var(--border-strong)] bg-[var(--modal-bg)] shadow-2xl p-3 space-y-3"
          >
            <div className="flex items-center justify-between gap-2 pb-2 border-b border-[var(--border-subtle)]">
              <button
                type="button"
                onClick={() => setViewYear((y) => y - 1)}
                className="p-1.5 rounded-lg hover:bg-[var(--surface-hover)] text-[var(--text-secondary)] hover:text-[var(--text-main)] cursor-pointer"
                aria-label="上一年"
              >
                <ChevronLeft className="w-4 h-4" />
              </button>
              <span className="text-sm font-bold text-[var(--text-main)] tabular-nums">
                {viewYear} 年
              </span>
              <button
                type="button"
                onClick={() => setViewYear((y) => y + 1)}
                className="p-1.5 rounded-lg hover:bg-[var(--surface-hover)] text-[var(--text-secondary)] hover:text-[var(--text-main)] cursor-pointer"
                aria-label="下一年"
              >
                <ChevronRight className="w-4 h-4" />
              </button>
            </div>

            <div className="grid grid-cols-3 gap-1.5">
              {Array.from({ length: 12 }, (_, idx) => {
                const m = idx + 1;
                const ym = formatYM(viewYear, m);
                const isSelected = value === ym;
                const isCurrent = viewYear === currentYear && m === currentMonth;
                return (
                  <button
                    key={ym}
                    type="button"
                    onClick={() => selectMonth(viewYear, m)}
                    className={`py-2 rounded-xl text-xs font-medium transition-colors cursor-pointer ${
                      isSelected
                        ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] font-semibold shadow-sm"
                        : isCurrent
                        ? "border border-[var(--accent-1)]/60 text-[var(--accent-1)] hover:bg-[var(--surface-hover)]"
                        : "text-[var(--text-secondary)] hover:bg-[var(--surface-hover)] hover:text-[var(--text-main)]"
                    }`}
                  >
                    {m}月
                  </button>
                );
              })}
            </div>

            <div className="flex items-center justify-between gap-2 pt-2 border-t border-[var(--border-subtle)] text-xs">
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={applyThisMonth}
                  className="px-2 py-1 rounded-lg bg-[var(--surface-hover)] text-[var(--text-main)] hover:text-[var(--accent-1)] cursor-pointer"
                >
                  本月
                </button>
                <button
                  type="button"
                  onClick={applyLastMonth}
                  className="px-2 py-1 rounded-lg bg-[var(--surface-hover)] text-[var(--text-main)] hover:text-[var(--accent-1)] cursor-pointer"
                >
                  上月
                </button>
              </div>
              <button
                type="button"
                onClick={() => clearValue()}
                className="px-2 py-1 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)] cursor-pointer"
              >
                清空
              </button>
            </div>
          </div>,
          document.body
        )}
    </div>
  );
}
