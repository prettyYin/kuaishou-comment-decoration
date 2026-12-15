import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Film, Play, X } from "lucide-react";

interface VideoPreviewCellProps {
  photoId: string;
  photoName?: string | null;
  coverUrl?: string | null;
  videoUrl?: string | null;
  onRequestRefreshMedia?: (photoId: string) => void;
  onOpenModal: () => void;
}

export function VideoPreviewCell({
  photoId,
  photoName,
  coverUrl,
  videoUrl,
  onRequestRefreshMedia,
  onOpenModal,
}: VideoPreviewCellProps) {
  const cellRef = useRef<HTMLButtonElement | null>(null);
  const enterTimerRef = useRef<number | null>(null);
  const leaveTimerRef = useRef<number | null>(null);
  const [hoverBox, setHoverBox] = useState<{ top: number; left: number } | null>(null);
  const [imgFailed, setImgFailed] = useState(false);

  const clearTimers = useCallback(() => {
    if (enterTimerRef.current !== null) {
      window.clearTimeout(enterTimerRef.current);
      enterTimerRef.current = null;
    }
    if (leaveTimerRef.current !== null) {
      window.clearTimeout(leaveTimerRef.current);
      leaveTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    setImgFailed(false);
  }, [coverUrl]);

  useEffect(() => {
    return () => clearTimers();
  }, [clearTimers]);

  const computePos = useCallback(() => {
    if (!cellRef.current) return null;
    const rect = cellRef.current.getBoundingClientRect();
    const cardW = 248;
    const cardH = 420;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    let left = rect.right + 12;
    if (left + cardW > vw - 16) {
      left = Math.max(12, rect.left - cardW - 12);
    }
    let top = rect.top - 40;
    if (top + cardH > vh - 16) {
      top = Math.max(12, vh - cardH - 16);
    }
    top = Math.max(12, top);
    return { top, left };
  }, []);

  const handleMouseEnter = () => {
    if (leaveTimerRef.current !== null) {
      window.clearTimeout(leaveTimerRef.current);
      leaveTimerRef.current = null;
    }
    if (!videoUrl && onRequestRefreshMedia) {
      onRequestRefreshMedia(photoId);
    }
    enterTimerRef.current = window.setTimeout(() => {
      const pos = computePos();
      if (pos) setHoverBox(pos);
    }, 180);
  };

  const handleMouseLeave = () => {
    if (enterTimerRef.current !== null) {
      window.clearTimeout(enterTimerRef.current);
      enterTimerRef.current = null;
    }
    leaveTimerRef.current = window.setTimeout(() => {
      setHoverBox(null);
    }, 140);
  };

  return (
    <>
      <button
        ref={cellRef}
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          setHoverBox(null);
          onOpenModal();
        }}
        onMouseEnter={handleMouseEnter}
        onMouseLeave={handleMouseLeave}
        className="relative w-11 h-16 rounded-lg overflow-hidden border border-[var(--border-subtle)] bg-[var(--surface-inset)] flex items-center justify-center group/vid shrink-0 cursor-pointer hover:border-[var(--accent-1)] transition-all"
      >
        {coverUrl && !imgFailed ? (
          <img
            src={coverUrl}
            alt={photoName || photoId}
            onError={() => setImgFailed(true)}
            className="w-full h-full object-cover group-hover/vid:scale-105 transition-transform duration-200"
          />
        ) : (
          <Film className="w-4 h-4 text-[var(--text-muted)]" />
        )}
        <span className="absolute inset-0 bg-black/25 group-hover/vid:bg-black/40 transition-colors flex items-center justify-center">
          <span className="w-5 h-5 rounded-full bg-black/65 border border-white/40 text-white flex items-center justify-center">
            <Play className="w-2.5 h-2.5 fill-white ml-0.5" />
          </span>
        </span>
      </button>

      {hoverBox &&
        (videoUrl || coverUrl) &&
        createPortal(
          <div
            style={{ top: hoverBox.top, left: hoverBox.left }}
            onMouseEnter={() => {
              if (leaveTimerRef.current !== null) {
                window.clearTimeout(leaveTimerRef.current);
                leaveTimerRef.current = null;
              }
            }}
            onMouseLeave={handleMouseLeave}
            className="fixed z-[130] w-[248px] rounded-2xl overflow-hidden border border-[var(--border-subtle)] bg-black shadow-2xl pointer-events-auto"
          >
            <div className="relative aspect-[9/16] bg-black flex items-center justify-center">
              {videoUrl ? (
                <video
                  src={videoUrl}
                  poster={coverUrl || undefined}
                  muted
                  autoPlay
                  loop
                  playsInline
                  controls
                  onError={() => onRequestRefreshMedia?.(photoId)}
                  className="w-full h-full object-contain"
                />
              ) : (
                <img
                  src={coverUrl || ""}
                  alt={photoName || photoId}
                  className="w-full h-full object-cover"
                />
              )}
            </div>
          </div>,
          document.body
        )}
    </>
  );
}

interface VideoPlayerModalProps {
  open: boolean;
  onClose: () => void;
  photoId: string;
  photoName?: string | null;
  coverUrl?: string | null;
  videoUrl?: string | null;
  onRequestRefreshMedia?: (photoId: string) => void;
}

export function VideoPlayerModal({
  open,
  onClose,
  photoId,
  photoName,
  coverUrl,
  videoUrl,
  onRequestRefreshMedia,
}: VideoPlayerModalProps) {
  useEffect(() => {
    if (!open) return;
    if (!videoUrl && onRequestRefreshMedia) {
      onRequestRefreshMedia(photoId);
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, photoId, videoUrl, onRequestRefreshMedia, onClose]);

  if (!open) return null;

  return createPortal(
    <div
      className="fixed inset-0 z-[150] bg-black/80 backdrop-blur-sm flex items-center justify-center p-4"
      onClick={onClose}
    >
      <div
        className="relative w-full max-w-4xl h-[82vh] rounded-2xl bg-[#18181b] border border-white/10 shadow-2xl overflow-hidden flex items-center justify-center"
        onClick={(e) => e.stopPropagation()}
      >
        <button
          type="button"
          onClick={onClose}
          className="absolute top-3 right-3 z-10 w-9 h-9 rounded-full bg-black/60 hover:bg-black/85 text-white/80 hover:text-white flex items-center justify-center border border-white/15 cursor-pointer"
          aria-label="关闭视频预览"
        >
          <X className="w-4 h-4" />
        </button>

        {videoUrl ? (
          <video
            src={videoUrl}
            poster={coverUrl || undefined}
            controls
            autoPlay
            playsInline
            onError={() => onRequestRefreshMedia?.(photoId)}
            className="max-h-full max-w-full object-contain"
          />
        ) : coverUrl ? (
          <div className="flex flex-col items-center gap-3 p-6">
            <img
              src={coverUrl}
              alt={photoName || photoId}
              className="max-h-[65vh] rounded-xl object-contain"
            />
            <span className="text-xs text-white/60">
              正在尝试获取可播放视频地址，如暂不可用可点击封面刷新...
            </span>
          </div>
        ) : (
          <div className="text-sm text-white/70">暂无可用视频地址</div>
        )}
      </div>
    </div>,
    document.body
  );
}
