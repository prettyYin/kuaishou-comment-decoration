import { useCallback, useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import { ChevronLeft, ChevronRight, Sparkles, X } from "lucide-react";
import { PAGE_TOURS, type PageTourKey, type TourStep } from "@/lib/onboardingSteps";

interface OnboardingTourProps {
  open: boolean;
  pageKey: PageTourKey | null;
  runId: number;
  onClose: () => void;
}

interface HighlightRect {
  top: number;
  left: number;
  width: number;
  height: number;
}

const CARD_MAX_WIDTH = 380;
const CARD_EST_HEIGHT = 240;
const PADDING = 8;

function isElementVisible(el: Element | null): el is HTMLElement {
  if (!el || !(el instanceof HTMLElement)) return false;
  const rect = el.getBoundingClientRect();
  return rect.width > 0 && rect.height > 0;
}

export function OnboardingTour({ open, pageKey, runId, onClose }: OnboardingTourProps) {
  const [activeSteps, setActiveSteps] = useState<TourStep[]>([]);
  const [stepIndex, setStepIndex] = useState(0);
  const [targetRect, setTargetRect] = useState<HighlightRect | null>(null);

  const pageConfig = pageKey ? PAGE_TOURS[pageKey] : null;

  // Scan visible DOM anchors when tour opens or reruns
  useEffect(() => {
    if (!open || !pageConfig) {
      setActiveSteps([]);
      setStepIndex(0);
      setTargetRect(null);
      return;
    }

    const filtered = pageConfig.steps.filter((step) => {
      if (!step.selector) return true;
      return isElementVisible(document.querySelector(step.selector));
    });

    if (filtered.length > 0) {
      setActiveSteps(filtered);
    } else if (pageConfig.steps.length > 0) {
      // Fallback: show first step centered so tour never opens blank
      setActiveSteps([{ ...pageConfig.steps[0], selector: undefined, placement: "center" }]);
    } else {
      setActiveSteps([]);
    }
    setStepIndex(0);
  }, [open, pageConfig, runId]);

  const currentStep = activeSteps[stepIndex] ?? null;

  const measureTarget = useCallback(() => {
    if (!open || !currentStep?.selector) {
      setTargetRect(null);
      return;
    }
    const el = document.querySelector(currentStep.selector);
    if (!isElementVisible(el)) {
      setTargetRect(null);
      return;
    }
    const rect = el.getBoundingClientRect();
    setTargetRect({
      top: Math.max(4, rect.top - PADDING),
      left: Math.max(4, rect.left - PADDING),
      width: Math.min(window.innerWidth - 8, rect.width + PADDING * 2),
      height: Math.min(window.innerHeight - 8, rect.height + PADDING * 2),
    });
  }, [open, currentStep]);

  // Scroll target into view smoothly if outside viewport, then measure
  useEffect(() => {
    if (!open || !currentStep) return;

    if (currentStep.selector) {
      const el = document.querySelector(currentStep.selector);
      if (isElementVisible(el)) {
        const r = el.getBoundingClientRect();
        if (r.top < 72 || r.bottom > window.innerHeight - 40) {
          el.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      }
    }

    measureTarget();
    const t1 = window.setTimeout(measureTarget, 180);
    const t2 = window.setTimeout(measureTarget, 420);

    window.addEventListener("resize", measureTarget);
    window.addEventListener("scroll", measureTarget, true);
    return () => {
      window.clearTimeout(t1);
      window.clearTimeout(t2);
      window.removeEventListener("resize", measureTarget);
      window.removeEventListener("scroll", measureTarget, true);
    };
  }, [open, currentStep, measureTarget]);

  const handleNext = useCallback(() => {
    if (stepIndex + 1 >= activeSteps.length) {
      onClose();
    } else {
      setStepIndex((i) => i + 1);
    }
  }, [stepIndex, activeSteps.length, onClose]);

  const handlePrev = useCallback(() => {
    setStepIndex((i) => Math.max(0, i - 1));
  }, []);

  // Keyboard navigation
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        handleNext();
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        handlePrev();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose, handleNext, handlePrev]);

  const cardPosition = useMemo(() => {
    const vw = typeof window !== "undefined" ? window.innerWidth : 1280;
    const vh = typeof window !== "undefined" ? window.innerHeight : 800;
    const cardW = Math.min(CARD_MAX_WIDTH, vw - 24);
    const clampLeft = (x: number) => Math.max(12, Math.min(x, vw - cardW - 12));
    const clampTop = (y: number) => Math.max(12, Math.min(y, vh - CARD_EST_HEIGHT - 12));

    if (!targetRect || currentStep?.placement === "center") {
      return {
        width: cardW,
        left: Math.round((vw - cardW) / 2),
        top: Math.round(Math.max(24, (vh - CARD_EST_HEIGHT) / 2)),
      };
    }

    const gap = 14;
    const spaceBelow = vh - (targetRect.top + targetRect.height);
    const spaceAbove = targetRect.top;
    const spaceRight = vw - (targetRect.left + targetRect.width);
    const spaceLeft = targetRect.left;

    const preferred = currentStep?.placement || "bottom";

    // Tall element spanning most of viewport -> place inside/top-right or bottom-center safely
    if (targetRect.height > vh * 0.72) {
      return {
        width: cardW,
        left: clampLeft(targetRect.left + targetRect.width - cardW - 16),
        top: clampTop(Math.max(20, targetRect.top + 20)),
      };
    }

    if (preferred === "right" && spaceRight >= cardW + gap) {
      return {
        width: cardW,
        left: clampLeft(targetRect.left + targetRect.width + gap),
        top: clampTop(targetRect.top),
      };
    }

    if (preferred === "left" && spaceLeft >= cardW + gap) {
      return {
        width: cardW,
        left: clampLeft(targetRect.left - cardW - gap),
        top: clampTop(targetRect.top),
      };
    }

    if (preferred === "top" && spaceAbove >= CARD_EST_HEIGHT + gap) {
      return {
        width: cardW,
        left: clampLeft(targetRect.left),
        top: clampTop(targetRect.top - CARD_EST_HEIGHT - gap),
      };
    }

    if (spaceBelow >= CARD_EST_HEIGHT + gap) {
      return {
        width: cardW,
        left: clampLeft(targetRect.left),
        top: clampTop(targetRect.top + targetRect.height + gap),
      };
    }

    if (spaceAbove >= CARD_EST_HEIGHT + gap) {
      return {
        width: cardW,
        left: clampLeft(targetRect.left),
        top: clampTop(targetRect.top - CARD_EST_HEIGHT - gap),
      };
    }

    return {
      width: cardW,
      left: clampLeft(targetRect.left + (targetRect.width - cardW) / 2),
      top: clampTop(targetRect.top + targetRect.height + gap),
    };
  }, [targetRect, currentStep]);

  if (!open || !pageConfig || !currentStep || typeof document === "undefined") {
    return null;
  }

  const isFirst = stepIndex === 0;
  const isLast = stepIndex + 1 >= activeSteps.length;

  const content = (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`${pageConfig.pageTitle} 新手引导`}
      className="fixed inset-0 z-[140] pointer-events-auto"
    >
      {/* Backdrop or Spotlight Cutout */}
      {targetRect ? (
        <>
          <div
            className="fixed inset-0 bg-transparent"
            onClick={onClose}
            aria-hidden="true"
          />
          <motion.div
            initial={{
              top: targetRect.top,
              left: targetRect.left,
              width: targetRect.width,
              height: targetRect.height,
              opacity: 0,
            }}
            animate={{
              top: targetRect.top,
              left: targetRect.left,
              width: targetRect.width,
              height: targetRect.height,
              opacity: 1,
            }}
            transition={{ type: "spring", stiffness: 280, damping: 28 }}
            className="fixed pointer-events-none rounded-2xl ring-2 ring-[var(--accent-1)]"
            style={{
              boxShadow:
                "0 0 0 9999px rgba(4, 6, 12, 0.68), 0 0 28px var(--glow-1)",
            }}
          />
        </>
      ) : (
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          onClick={onClose}
          className="fixed inset-0 bg-[var(--backdrop-bg)] backdrop-blur-[2px]"
        />
      )}

      {/* Floating Tour Bubble Card (Opaque --modal-bg) */}
      <motion.div
        initial={{ opacity: 0, scale: 0.94, y: 8 }}
        animate={{
          opacity: 1,
          scale: 1,
          y: 0,
          left: cardPosition.left,
          top: cardPosition.top,
          width: cardPosition.width,
        }}
        transition={{ type: "spring", stiffness: 320, damping: 28 }}
        onClick={(e) => e.stopPropagation()}
        className="fixed z-[141] rounded-2xl bg-[var(--modal-bg)] border border-[var(--border-strong)] shadow-2xl overflow-hidden"
      >
        {/* Header */}
        <div className="px-4 py-3 border-b border-[var(--border-subtle)] flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <motion.div
              animate={{ rotate: [0, 12, -8, 0] }}
              transition={{ duration: 2.4, repeat: Infinity, ease: "easeInOut" }}
              className="w-7 h-7 rounded-lg bg-gradient-to-br from-[var(--accent-1)] to-[var(--accent-3)] flex items-center justify-center shrink-0 shadow-sm"
            >
              <Sparkles className="w-3.5 h-3.5 text-[var(--text-on-accent)]" />
            </motion.div>
            <div className="flex items-center gap-1.5 min-w-0">
              <span className="text-[11px] font-semibold px-2 py-0.5 rounded-full badge-violet truncate">
                {pageConfig.pageTitle}
              </span>
              <span className="text-[11px] font-mono text-[var(--text-muted)] shrink-0">
                {stepIndex + 1} / {activeSteps.length}
              </span>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            title="跳过引导"
            className="p-1 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)] transition cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body with animated step transition */}
        <div className="px-4 py-3.5 min-h-[96px]">
          <AnimatePresence mode="wait">
            <motion.div
              key={currentStep.id}
              initial={{ opacity: 0, x: 10 }}
              animate={{ opacity: 1, x: 0 }}
              exit={{ opacity: 0, x: -10 }}
              transition={{ duration: 0.18 }}
              className="space-y-1.5"
            >
              <h4 className="text-sm font-bold text-[var(--text-main)] leading-snug">
                {currentStep.title}
              </h4>
              <p className="text-xs text-[var(--text-secondary)] leading-relaxed">
                {currentStep.description}
              </p>
            </motion.div>
          </AnimatePresence>
        </div>

        {/* Footer */}
        <div className="px-4 py-3 border-t border-[var(--border-subtle)] bg-[var(--surface-inset)] flex items-center justify-between gap-2">
          {/* Progress Dots */}
          <div className="flex items-center gap-1.5">
            {activeSteps.map((s, idx) => (
              <button
                key={s.id}
                type="button"
                onClick={() => setStepIndex(idx)}
                aria-label={`跳转到第 ${idx + 1} 步`}
                className={`h-1.5 rounded-full transition-all cursor-pointer ${
                  idx === stepIndex
                    ? "w-5 bg-[var(--accent-1)]"
                    : "w-1.5 bg-[var(--border-strong)] hover:bg-[var(--text-muted)]"
                }`}
              />
            ))}
          </div>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={onClose}
              className="px-2.5 py-1.5 rounded-lg text-[11px] font-medium text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)] transition cursor-pointer"
            >
              跳过
            </button>
            {!isFirst && (
              <button
                type="button"
                onClick={handlePrev}
                className="inline-flex items-center gap-0.5 px-2.5 py-1.5 rounded-lg theme-btn-secondary text-[11px] font-medium cursor-pointer"
              >
                <ChevronLeft className="w-3.5 h-3.5" />
                上一步
              </button>
            )}
            <button
              type="button"
              onClick={handleNext}
              className="inline-flex items-center gap-0.5 px-3 py-1.5 rounded-lg theme-btn-primary text-[11px] font-semibold cursor-pointer"
            >
              {isLast ? "完成引导" : "下一步"}
              {!isLast && <ChevronRight className="w-3.5 h-3.5" />}
            </button>
          </div>
        </div>
      </motion.div>
    </div>
  );

  return createPortal(content, document.body);
}
