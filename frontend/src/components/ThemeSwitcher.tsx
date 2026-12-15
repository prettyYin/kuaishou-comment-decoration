import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import { Check, Palette, Sun, Moon, X } from "lucide-react";
import { useTheme, type ThemeDefinition } from "@/lib/theme";

interface ThemeSwitcherProps {
  variant?: "sidebar" | "compact" | "pill";
  className?: string;
}

function ThemeCard({
  item,
  active,
  onSelect,
}: {
  item: ThemeDefinition;
  active: boolean;
  onSelect: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onSelect}
      data-theme-option={item.id}
      aria-pressed={active}
      className={`group relative w-full text-left p-3.5 rounded-2xl border transition-all cursor-pointer ${
        active
          ? "border-[var(--accent-1)] bg-[var(--surface-hover)] shadow-[0_0_20px_var(--glow-1)]"
          : "border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]"
      }`}
    >
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          {/* 3-swatch color preview */}
          <div className="flex items-center -space-x-1.5 shrink-0 p-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-alt)]">
            {item.swatches.map((hex, idx) => (
              <span
                key={`${item.id}-swatch-${idx}`}
                className="w-4 h-4 rounded-full border border-black/20 shadow-sm"
                style={{ backgroundColor: hex }}
              />
            ))}
          </div>

          <div className="flex items-center gap-2 flex-wrap min-w-0">
            <span className="text-sm font-bold text-[var(--text-main)]">{item.name}</span>
            <span className="inline-flex items-center gap-1 text-[10px] px-1.5 py-0.5 rounded-md border border-[var(--border-subtle)] bg-[var(--surface-alt)] text-[var(--text-muted)]">
              {item.isLight ? <Sun className="w-2.5 h-2.5" /> : <Moon className="w-2.5 h-2.5" />}
              {item.isLight ? "浅色" : "暗色"}
            </span>
          </div>
        </div>

        <div
          className={`w-6 h-6 rounded-full flex items-center justify-center shrink-0 transition-colors ${
            active
              ? "bg-[var(--accent-1)] text-[var(--text-on-accent)]"
              : "border border-[var(--border-subtle)] bg-[var(--surface-alt)] text-transparent group-hover:border-[var(--border-strong)]"
          }`}
        >
          <Check className="w-3.5 h-3.5" />
        </div>
      </div>
    </button>
  );
}

export function ThemeSwitcher({ variant = "sidebar", className = "" }: ThemeSwitcherProps) {
  const { theme, setTheme, currentTheme, themes } = useTheme();
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  const modalContent =
    typeof document !== "undefined"
      ? createPortal(
          <AnimatePresence>
            {open && (
              <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                className="fixed inset-0 z-[100] flex items-center justify-center p-4 bg-[var(--backdrop-bg)] backdrop-blur-md"
                onClick={() => setOpen(false)}
              >
                <motion.div
                  initial={{ opacity: 0, scale: 0.95, y: 10 }}
                  animate={{ opacity: 1, scale: 1, y: 0 }}
                  exit={{ opacity: 0, scale: 0.95, y: 10 }}
                  transition={{ type: "spring", stiffness: 320, damping: 28 }}
                  onClick={(e) => e.stopPropagation()}
                  role="dialog"
                  aria-modal="true"
                  aria-label="护眼配色主题切换"
                  className="w-full max-w-2xl max-h-[88vh] flex flex-col rounded-2xl theme-modal shadow-2xl overflow-hidden"
                >
                  <div className="flex items-center justify-between gap-4 px-6 py-4 border-b border-[var(--border-subtle)]">
                    <div className="flex items-center gap-2.5">
                      <div className="w-9 h-9 rounded-xl theme-btn-primary flex items-center justify-center shrink-0">
                        <Palette className="w-4 h-4" />
                      </div>
                      <h3 className="text-base font-bold text-[var(--text-main)]">
                        护眼配色主题切换
                      </h3>
                    </div>
                    <button
                      type="button"
                      onClick={() => setOpen(false)}
                      className="w-8 h-8 rounded-full border border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)] flex items-center justify-center text-[var(--text-muted)] hover:text-[var(--text-main)] transition-colors cursor-pointer"
                      aria-label="关闭主题切换弹窗"
                    >
                      <X className="w-4 h-4" />
                    </button>
                  </div>

                  <div className="p-5 overflow-y-auto grid grid-cols-1 sm:grid-cols-2 gap-3">
                    {themes.map((item) => (
                      <ThemeCard
                        key={item.id}
                        item={item}
                        active={theme === item.id}
                        onSelect={() => {
                          setTheme(item.id);
                          setOpen(false);
                        }}
                      />
                    ))}
                  </div>
                </motion.div>
              </motion.div>
            )}
          </AnimatePresence>,
          document.body
        )
      : null;

  return (
    <>
      {variant === "compact" ? (
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-label="切换配色主题"
          title={`当前主题：${currentTheme.name}`}
          className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)] text-[var(--text-main)] text-xs font-medium transition-colors cursor-pointer ${className}`}
        >
          <Palette className="w-3.5 h-3.5 text-[var(--accent-1)]" />
          <span className="hidden sm:inline">{currentTheme.name}</span>
        </button>
      ) : variant === "pill" ? (
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-label="切换配色主题"
          className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)] text-[var(--text-main)] text-xs font-medium shadow-sm backdrop-blur-xl transition-colors cursor-pointer ${className}`}
        >
          <div className="flex items-center -space-x-1">
            {currentTheme.swatches.map((hex, i) => (
              <span
                key={`pill-${i}`}
                className="w-3 h-3 rounded-full border border-black/20"
                style={{ backgroundColor: hex }}
              />
            ))}
          </div>
          <span>{currentTheme.name}</span>
          <Palette className="w-3.5 h-3.5 text-[var(--accent-1)]" />
        </button>
      ) : (
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-label="切换配色主题"
          className={`w-full flex items-center justify-between gap-2 px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)] transition-colors cursor-pointer ${className}`}
        >
          <span className="flex items-center gap-2 min-w-0">
            <Palette className="w-4 h-4 text-[var(--accent-1)] shrink-0" />
            <span className="text-xs font-medium text-[var(--text-main)] truncate">
              主题 · {currentTheme.name}
            </span>
          </span>
          <span className="flex items-center -space-x-1 shrink-0">
            {currentTheme.swatches.map((hex, i) => (
              <span
                key={`sb-${i}`}
                className="w-3 h-3 rounded-full border border-black/20"
                style={{ backgroundColor: hex }}
              />
            ))}
          </span>
        </button>
      )}
      {modalContent}
    </>
  );
}
