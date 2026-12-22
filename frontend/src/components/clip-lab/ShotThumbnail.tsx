import { createContext, memo, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { clipApi, type ThumbnailIndex } from "@/lib/clipLab";
import { SourceFrame } from "./SourceFrame";

interface Sheets extends ThumbnailIndex {
  pages: (HTMLImageElement | null)[];
}

// undefined means loading. A null index/page falls back to the exact frame API.
const SheetContext = createContext<Sheets | null | undefined>(undefined);

export function ThumbnailSheets({ sourceId, children }: { sourceId: number; children: ReactNode }) {
  const [sheets, setSheets] = useState<Sheets | null>();
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const urls: string[] = [];
    let timer: number;
    async function load(attempt = 0) {
      const index = await clipApi.thumbnailIndex(sourceId, signal).catch(() => null);
      if (signal.aborted) return;
      if (!index?.frames.length) {
        setSheets(null);
        // Old imports are backfilled by the worker. Keep the viewer usable meanwhile.
        if (attempt < 5) timer = window.setTimeout(() => void load(attempt + 1), 2000 * (attempt + 1));
        return;
      }
      const pages: Sheets["pages"] = [];
      const count = Math.ceil(index.frames.length / (index.columns * index.rows));
      for (let page = 0; page < count && !signal.aborted; page++) {
        try {
          const blob = await clipApi.thumbnailSheet(sourceId, page, signal);
          if (signal.aborted) return;
          const image = new Image();
          image.src = URL.createObjectURL(blob);
          urls.push(image.src);
          await image.decode();
          pages.push(image);
        } catch {
          pages.push(null);
        }
        if (!signal.aborted) setSheets({ ...index, pages: [...pages] });
      }
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
      urls.forEach((url) => URL.revokeObjectURL(url));
    };
  }, [sourceId]);
  return <SheetContext.Provider value={sheets}>{children}</SheetContext.Provider>;
}

// The nearest sample must still belong to this physical shot, including after a cut edit.
function findSample(frames: number[], frame: number, start: number, end: number) {
  let lo = 0;
  let hi = frames.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (frames[mid] < frame) lo = mid + 1;
    else hi = mid;
  }
  const before = frames[lo - 1];
  const after = frames[lo];
  if (before >= start && (!(after < end) || frame - before < after - frame)) return lo - 1;
  return after < end ? lo : -1;
}

interface ThumbnailProps {
  frame: number;
  start: number;
  end: number;
  timeline?: boolean;
}

export const ShotThumbnail = memo(function ShotThumbnail({ frame, start, end, timeline }: ThumbnailProps) {
  const sheets = useContext(SheetContext);
  const canvas = useRef<HTMLCanvasElement>(null);
  const index = sheets ? findSample(sheets.frames, frame, start, end) : -1;
  const capacity = sheets ? sheets.columns * sheets.rows : 1;
  const image = sheets?.pages[Math.floor(index / capacity)];
  const sample = sheets?.frames[index];
  const columns = sheets?.columns ?? 1;
  const rows = sheets?.rows ?? 1;
  // Draw from the already decoded page before the browser paints a newly opened row.
  useLayoutEffect(() => {
    const el = canvas.current;
    if (!el || !image) return;
    const w = image.naturalWidth / columns;
    const h = image.naturalHeight / rows;
    const tile = index % capacity;
    el.width = w;
    el.height = h;
    el.getContext("2d")?.drawImage(image, tile % columns * w, Math.floor(tile / columns) * h,
      w, h, 0, 0, w, h);
  }, [image, index, columns, rows, capacity]);

  // A newly edited shot may be absent from the immutable sheets. Use the
  // same-shot sample underneath until the requested frame finishes decoding.
  const fetchFrame = sheets !== undefined &&
    (index < 0 || image === null || (!timeline && sample !== frame));
  return <span className="clip-frame clip-thumbnail" data-sample={image ? sample : undefined}>
    {image && <canvas ref={canvas} aria-hidden="true" />}
    {fetchFrame && <SourceFrame frame={frame} priority={!timeline} />}
  </span>;
});
