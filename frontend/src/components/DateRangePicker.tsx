import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  Calendar,
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
  X,
} from "lucide-react";

interface DateRangePickerProps {
  startDate: string;
  endDate: string;
  onChange: (startDate: string, endDate: string) => void;
  maxDays?: number | null;
  prefix?: string;
  placeholder?: string;
  className?: string;
}

const WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"];

function formatYMD(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function parseYMD(str: string): Date | null {
  if (!str) return null;
  const parts = str.split("-").map(Number);
  if (parts.length !== 3 || parts.some((n) => Number.isNaN(n))) return null;
  return new Date(parts[0], parts[1] - 1, parts[2]);
}

function addMonths(d: Date, delta: number): Date {
  return new Date(d.getFullYear(), d.getMonth() + delta, 1);
}

function buildMonthGrid(year: number, monthIndex: number): Array<{ date: Date; inMonth: boolean }> {
  const firstDay = new Date(year, monthIndex, 1);
  // Monday=0 .. Sunday=6
  const startOffset = (firstDay.getDay() + 6) % 7;
  const gridStart = new Date(year, monthIndex, 1 - startOffset);
  const cells: Array<{ date: Date; inMonth: boolean }> = [];
  for (let i = 0; i < 42; i++) {
    const cellDate = new Date(gridStart.getFullYear(), gridStart.getMonth(), gridStart.getDate() + i);
    cells.push({
      date: cellDate,
      inMonth: cellDate.getMonth() === monthIndex,
    });
  }
  return cells;
}

export function DateRangePicker({
  startDate,
  endDate,
  onChange,
  maxDays = 90,
  prefix,
  placeholder,
  className = "",
}: DateRangePickerProps) {
  const today = useMemo(() => {
    const now = new Date();
    return new Date(now.getFullYear(), now.getMonth(), now.getDate());
  }, []);
  const todayStr = useMemo(() => formatYMD(today), [today]);

  const [open, setOpen] = useState(false);
  const [draftStart, setDraftStart] = useState<string>(startDate);
  const [draftEnd, setDraftEnd] = useState<string>(endDate);
  const [hoverDate, setHoverDate] = useState<string>("");
  const [leftMonth, setLeftMonth] = useState<Date>(() => {
    const parsed = parseYMD(startDate);
    if (parsed) return new Date(parsed.getFullYear(), parsed.getMonth(), 1);
    return new Date(today.getFullYear(), today.getMonth() - 1, 1);
  });
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setDraftStart(startDate);
    setDraftEnd(endDate);
  }, [startDate, endDate]);

  const updatePos = useCallback(() => {
    const el = containerRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const estWidth = Math.min(548, window.innerWidth - 16);
    const estHeight = 380;
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - estWidth - 8));
    const top = Math.max(
      8,
      Math.min(rect.bottom + 8, window.innerHeight - estHeight - 8)
    );
    setPos({ top, left });
  }, []);

  useEffect(() => {
    if (!open) return;
    updatePos();
    const onDocClick = (e: MouseEvent) => {
      const target = e.target as Node;
      if (
        containerRef.current?.contains(target) ||
        popoverRef.current?.contains(target)
      ) {
        return;
      }
      setOpen(false);
    };
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onEsc);
    window.addEventListener("resize", updatePos);
    window.addEventListener("scroll", updatePos, true);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onEsc);
      window.removeEventListener("resize", updatePos);
      window.removeEventListener("scroll", updatePos, true);
    };
  }, [open, updatePos]);

  const rightMonth = useMemo(() => addMonths(leftMonth, 1), [leftMonth]);
  const hasMaxDays = typeof maxDays === "number" && maxDays > 0;

  const applyPreset = (preset: "today" | "yesterday" | "7d" | "30d" | "90d") => {
    let s = today;
    let e = today;
    if (preset === "yesterday") {
      const y = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
      s = y;
      e = y;
    } else if (preset === "7d") {
      s = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 6);
    } else if (preset === "30d") {
      s = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 29);
    } else if (preset === "90d") {
      s = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 89);
    }
    const sStr = formatYMD(s);
    const eStr = formatYMD(e);
    setDraftStart(sStr);
    setDraftEnd(eStr);
    onChange(sStr, eStr);
    setOpen(false);
  };

  const draftStartDateObj = useMemo(() => parseYMD(draftStart), [draftStart]);

  const isExceedingSpan = (date: Date): boolean => {
    if (!hasMaxDays || !draftStartDateObj || draftEnd) return false;
    const diffDays = Math.abs(
      Math.round((date.getTime() - draftStartDateObj.getTime()) / (24 * 3600 * 1000))
    );
    return diffDays > (maxDays as number);
  };

  const handleDayClick = (dateStr: string) => {
    if (dateStr > todayStr) return;
    if (!draftStart || (draftStart && draftEnd)) {
      setDraftStart(dateStr);
      setDraftEnd("");
      return;
    }
    let s = draftStart;
    let e = dateStr;
    if (e < s) {
      [s, e] = [e, s];
    }
    if (hasMaxDays) {
      const sDate = parseYMD(s);
      const eDate = parseYMD(e);
      if (sDate && eDate) {
        const diffDays = Math.round((eDate.getTime() - sDate.getTime()) / (24 * 3600 * 1000));
        if (diffDays > (maxDays as number)) {
          const clampedStart = new Date(
            eDate.getFullYear(),
            eDate.getMonth(),
            eDate.getDate() - (maxDays as number)
          );
          s = formatYMD(clampedStart);
        }
      }
    }
    setDraftStart(s);
    setDraftEnd(e);
    onChange(s, e);
    setOpen(false);
  };

  const previewEnd = draftStart && !draftEnd ? hoverDate : draftEnd;
  const rangeMin =
    draftStart && previewEnd ? (draftStart <= previewEnd ? draftStart : previewEnd) : draftStart;
  const rangeMax =
    draftStart && previewEnd ? (draftStart <= previewEnd ? previewEnd : draftStart) : draftEnd;

  const renderMonth = (monthDate: Date) => {
    const y = monthDate.getFullYear();
    const m = monthDate.getMonth();
    const cells = buildMonthGrid(y, m);
    return (
      <div className="w-[244px]">
        <div className="grid grid-cols-7 text-center text-[11px] font-medium text-[var(--text-muted)] mb-1.5">
          {WEEKDAYS.map((w) => (
            <div key={w} className="py-1">
              {w}
            </div>
          ))}
        </div>
        <div className="grid grid-cols-7 gap-y-0.5 text-center text-xs">
          {cells.map(({ date, inMonth }) => {
            const dStr = formatYMD(date);
            const isFuture = dStr > todayStr;
            const outOfSpan = isExceedingSpan(date);
            const isDisabled = !inMonth || isFuture || outOfSpan;
            const isToday = dStr === todayStr;
            const isStart = inMonth && Boolean(rangeMin && dStr === rangeMin);
            const isEnd = inMonth && Boolean(rangeMax && dStr === rangeMax);
            const isEndpoint = isStart || isEnd;
            const isInRange =
              inMonth && Boolean(rangeMin && rangeMax && dStr > rangeMin && dStr < rangeMax);

            return (
              <button
                key={dStr}
                type="button"
                disabled={isDisabled}
                onMouseEnter={() => {
                  if (!isDisabled && draftStart && !draftEnd) {
                    setHoverDate(dStr);
                  }
                }}
                onClick={() => handleDayClick(dStr)}
                className={`h-8 w-full flex items-center justify-center text-xs transition-all ${
                  !inMonth
                    ? "text-[var(--text-muted)]/20 cursor-default"
                    : isFuture || outOfSpan
                    ? "text-[var(--text-muted)]/25 opacity-40 cursor-not-allowed"
                    : isEndpoint
                    ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] font-bold rounded-lg ring-2 ring-[var(--accent-1)]/50 ring-offset-1 ring-offset-[var(--modal-bg)] shadow-sm cursor-pointer"
                    : isInRange
                    ? "bg-[var(--accent-1)]/20 text-[var(--text-main)] font-medium cursor-pointer"
                    : draftStart && !draftEnd
                    ? "bg-[var(--accent-1)]/[0.08] border border-[var(--accent-1)]/25 text-[var(--text-main)] rounded-lg cursor-pointer hover:bg-[var(--accent-1)]/25 hover:border-[var(--accent-1)]/60"
                    : isToday
                    ? "border border-[var(--accent-1)] text-[var(--accent-1)] font-semibold rounded-lg cursor-pointer hover:bg-[var(--surface-hover)]"
                    : "text-[var(--text-main)] rounded-lg cursor-pointer hover:bg-[var(--surface-hover)]"
                }`}
              >
                {date.getDate()}
              </button>
            );
          })}
        </div>
      </div>
    );
  };

  const hasSelection = Boolean(startDate || endDate);
  const compactSummary = useMemo(() => {
    if (startDate && endDate) {
      const rangeStr = startDate === endDate ? startDate : `${startDate} ~ ${endDate}`;
      return prefix && startDate === endDate ? `${prefix}：${rangeStr}` : rangeStr;
    }
    if (startDate) return `${prefix ? `${prefix} ` : ""}${startDate} 起`;
    if (endDate) return `${prefix ? `${prefix} ` : ""}至 ${endDate}`;
    return placeholder || "";
  }, [startDate, endDate, prefix, placeholder]);

  return (
    <div ref={containerRef} className={`relative ${className}`}>
      <div
        onClick={() => setOpen((v) => !v)}
        role="button"
        tabIndex={0}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            setOpen((v) => !v);
          }
        }}
        className={`flex items-center justify-between gap-2 px-3 py-2 rounded-xl theme-input text-sm cursor-pointer select-none transition-all ${
          open ? "border-[var(--accent-1)] ring-2 ring-[var(--accent-1)]/20" : ""
        } ${
          placeholder ? "w-full min-w-0" : "min-w-[250px]"
        }`}
      >
        {placeholder ? (
          <div className="flex items-center gap-2 min-w-0 flex-1">
            <Calendar className="w-4 h-4 text-[var(--accent-1)] shrink-0" />
            <span
              className={`truncate text-sm ${
                hasSelection
                  ? "text-[var(--text-main)] font-medium font-mono text-xs"
                  : "text-[var(--text-secondary)]"
              }`}
            >
              {compactSummary}
            </span>
          </div>
        ) : (
          <div className="flex items-center gap-2 text-xs">
            <span className={startDate ? "text-[var(--text-main)] font-mono" : "text-[var(--text-muted)]"}>
              {startDate || "开始日期"}
            </span>
            <span className="text-[var(--text-muted)]">→</span>
            <span className={endDate ? "text-[var(--text-main)] font-mono" : "text-[var(--text-muted)]"}>
              {endDate || "结束日期"}
            </span>
          </div>
        )}
        <div className="flex items-center gap-1 shrink-0">
          {hasSelection && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                setDraftStart("");
                setDraftEnd("");
                onChange("", "");
              }}
              className="p-0.5 rounded hover:bg-[var(--surface-hover)] text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
              title="清除日期范围"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          )}
          {!placeholder && <Calendar className="w-4 h-4 text-[var(--text-muted)]" />}
        </div>
      </div>

      {open &&
        pos &&
        createPortal(
          <div
            ref={popoverRef}
            style={{ top: pos.top, left: pos.left }}
            className="fixed z-[200] rounded-2xl border border-[var(--border-strong)] bg-[var(--modal-bg)] shadow-2xl p-4 w-max max-w-[92vw]"
          >
            {/* Dual-month Navigation Header */}
            <div className="flex items-center justify-between gap-4 pb-3 mb-3 border-b border-[var(--border-subtle)]">
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => setLeftMonth((m) => addMonths(m, -12))}
                  className="p-1 rounded-lg hover:bg-[var(--surface-hover)] text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
                  title="上一年"
                >
                  <ChevronsLeft className="w-4 h-4" />
                </button>
                <button
                  type="button"
                  onClick={() => setLeftMonth((m) => addMonths(m, -1))}
                  className="p-1 rounded-lg hover:bg-[var(--surface-hover)] text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
                  title="上一月"
                >
                  <ChevronLeft className="w-4 h-4" />
                </button>
              </div>
              <div className="flex items-center gap-12 text-xs font-bold text-[var(--text-main)]">
                <span>
                  {leftMonth.getFullYear()}年 {leftMonth.getMonth() + 1}月
                </span>
                <span>
                  {rightMonth.getFullYear()}年 {rightMonth.getMonth() + 1}月
                </span>
              </div>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => setLeftMonth((m) => addMonths(m, 1))}
                  className="p-1 rounded-lg hover:bg-[var(--surface-hover)] text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
                  title="下一月"
                >
                  <ChevronRight className="w-4 h-4" />
                </button>
                <button
                  type="button"
                  onClick={() => setLeftMonth((m) => addMonths(m, 12))}
                  className="p-1 rounded-lg hover:bg-[var(--surface-hover)] text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
                  title="下一年"
                >
                  <ChevronsRight className="w-4 h-4" />
                </button>
              </div>
            </div>

            {/* Two side-by-side months */}
            {draftStart && !draftEnd && (
              <div className="mb-2.5 px-2.5 py-1.5 rounded-lg bg-[var(--accent-1)]/10 border border-[var(--accent-1)]/25 text-[11px] text-[var(--text-main)] flex items-center justify-between gap-2">
                <span>
                  已选开始日期 <strong className="font-mono text-[var(--accent-1)]">{draftStart}</strong>，请点击高亮范围内的结束日期
                </span>
                {hasMaxDays && <span className="text-[var(--text-muted)] shrink-0">跨度限 {maxDays} 天</span>}
              </div>
            )}
            <div className="flex flex-col sm:flex-row gap-5">
              {renderMonth(leftMonth)}
              <div className="hidden sm:block w-px bg-[var(--border-subtle)]" />
              {renderMonth(rightMonth)}
            </div>

            {/* Quick presets footer */}
            <div className="pt-3 mt-3 border-t border-[var(--border-subtle)] flex items-center justify-between gap-2 flex-wrap">
              <div className="flex items-center gap-1.5 flex-wrap">
                {(
                  [
                    { key: "today", label: "今天", span: 0 },
                    { key: "yesterday", label: "昨天", span: 0 },
                    { key: "7d", label: "最近7天", span: 6 },
                    { key: "30d", label: "最近1个月", span: 29 },
                    { key: "90d", label: "最近3个月", span: 89 },
                  ] as const
                )
                  .filter((item) => !hasMaxDays || item.span <= (maxDays as number))
                  .map((item) => (
                  <button
                    key={item.key}
                    type="button"
                    onClick={() => applyPreset(item.key)}
                    className="px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-inset)] hover:bg-[var(--surface-hover)] text-xs text-[var(--text-main)] cursor-pointer transition-colors"
                  >
                    {item.label}
                  </button>
                ))}
              </div>
              {hasMaxDays && (
                <span className="text-[11px] text-[var(--text-muted)]">
                  单次查询跨度限 {maxDays} 天内
                </span>
              )}
            </div>
          </div>,
          document.body
        )}
    </div>
  );
}
