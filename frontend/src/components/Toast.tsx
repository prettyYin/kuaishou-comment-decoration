import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from "lucide-react";

type ToastType = "success" | "error" | "warning" | "info";

interface ToastItem {
  id: string;
  type: ToastType;
  message: string;
}

interface ToastContextValue {
  showToast: (message: string, type?: ToastType) => void;
}

const TOAST_DURATION_MS = 4000;

const ToastContext = createContext<ToastContextValue | null>(null);

const ICON_MAP: Record<ToastType, React.ReactNode> = {
  success: <CheckCircle2 className="w-4 h-4 text-[var(--tone-emerald-text)] shrink-0" />,
  error: <XCircle className="w-4 h-4 text-[var(--tone-rose-text)] shrink-0" />,
  warning: <AlertTriangle className="w-4 h-4 text-[var(--tone-amber-text)] shrink-0" />,
  info: <Info className="w-4 h-4 text-[var(--tone-sky-text)] shrink-0" />,
};

const BORDER_MAP: Record<ToastType, string> = {
  success: "border-[var(--badge-emerald-border)]",
  error: "border-[var(--badge-rose-border)]",
  warning: "border-[var(--badge-amber-border)]",
  info: "border-[var(--border-strong)]",
};

const PROGRESS_MAP: Record<ToastType, string> = {
  success: "bg-[var(--tone-emerald-text)]",
  error: "bg-[var(--tone-rose-text)]",
  warning: "bg-[var(--tone-amber-text)]",
  info: "bg-[var(--tone-sky-text)]",
};

function ToastCard({
  toast,
  onClose,
}: {
  toast: ToastItem;
  onClose: (id: string) => void;
}) {
  const [paused, setPaused] = useState(false);
  const remainingRef = useRef<number>(TOAST_DURATION_MS);
  const startedAtRef = useRef<number>(0);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (paused) {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
      return;
    }

    startedAtRef.current = performance.now();
    timerRef.current = setTimeout(() => {
      onClose(toast.id);
    }, remainingRef.current);

    return () => {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [paused, toast.id, onClose]);

  const handleMouseEnter = () => {
    if (paused) return;
    if (startedAtRef.current > 0) {
      const elapsed = performance.now() - startedAtRef.current;
      remainingRef.current = Math.max(300, remainingRef.current - elapsed);
    }
    setPaused(true);
  };

  const handleMouseLeave = () => {
    setPaused(false);
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: -12, scale: 0.96 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      exit={{ opacity: 0, y: -8, scale: 0.96 }}
      onMouseEnter={handleMouseEnter}
      onMouseLeave={handleMouseLeave}
      className={`pointer-events-auto relative overflow-hidden flex items-center gap-3 px-4 py-3 rounded-xl border backdrop-blur-xl shadow-2xl bg-[var(--toast-bg)] text-[var(--toast-text)] ${BORDER_MAP[toast.type]}`}
    >
      {ICON_MAP[toast.type]}
      <span className="text-sm text-[var(--toast-text)] flex-1 break-words">{toast.message}</span>
      <button
        type="button"
        onClick={() => onClose(toast.id)}
        className="text-[var(--text-muted)] hover:text-[var(--text-main)] transition-colors cursor-pointer"
        aria-label="关闭提示"
      >
        <X className="w-4 h-4" />
      </button>
      <div
        aria-hidden="true"
        className={`absolute bottom-0 left-0 right-0 h-[2px] origin-left opacity-70 ${PROGRESS_MAP[toast.type]}`}
        style={{
          animation: `toastCountdown ${TOAST_DURATION_MS}ms linear forwards`,
          animationPlayState: paused ? "paused" : "running",
        }}
      />
    </motion.div>
  );
}

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);

  const remove = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const showToast = useCallback((message: string, type: ToastType = "info") => {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    setToasts((prev) => [...prev.slice(-4), { id, type, message }]);
  }, []);

  return (
    <ToastContext.Provider value={{ showToast }}>
      <style>{`@keyframes toastCountdown { from { transform: scaleX(1); } to { transform: scaleX(0); } }`}</style>
      {children}
      <div className="fixed top-4 right-4 z-[9999] flex flex-col gap-2 max-w-sm w-full pointer-events-none px-4 sm:px-0">
        <AnimatePresence>
          {toasts.map((t) => (
            <ToastCard key={t.id} toast={t} onClose={remove} />
          ))}
        </AnimatePresence>
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const ctx = useContext(ToastContext);
  if (!ctx) {
    throw new Error("useToast must be used inside ToastProvider");
  }
  return ctx;
}
