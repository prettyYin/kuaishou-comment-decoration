import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ImageOff, LoaderCircle } from "lucide-react";
import { clipApi } from "@/lib/clipLab";

type Load = (image: Blob | null) => void;
interface Request {
  callbacks: Set<Load>;
  priority: number;
  controller?: AbortController;
}

// A seek can queue dozens of uncached source frame decodes. Keep at most two
// running and let the two comparison panes jump ahead of strip thumbnails.
function createPool(id: number, clean: boolean) {
  const cache = new Map<number, Blob>();
  const jobs = new Map<number, Request>();
  let active = 0;
  function run() {
    if (active >= 2) return;
    const queued = [...jobs].filter(([, task]) => !task.controller);
    const next = queued.find(([, task]) => task.priority === 2)
      ?? queued.find(([, task]) => task.priority === 1) ?? queued[0];
    if (!next) return;
    const [frame, task] = next;
    const controller = new AbortController();
    task.controller = controller;
    active++;
    const load = clean ? clipApi.cleanFrame : clipApi.frame;
    load(id, frame, controller.signal)
      .then((blob) => {
        if (!controller.signal.aborted) {
          cache.set(frame, blob);
          if (cache.size > 48) cache.delete(cache.keys().next().value!);
          task.callbacks.forEach((callback) => callback(blob));
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) task.callbacks.forEach((callback) => callback(null));
      })
      .finally(() => {
        if (jobs.get(frame) === task) jobs.delete(frame);
        active--;
        run();
      });
  }
  return {
    clean,
    watch(frame: number, priority: number, callback: Load) {
      const hit = cache.get(frame);
      if (hit) {
        callback(hit);
        return () => {};
      }
      const job: Request = jobs.get(frame) ?? { callbacks: new Set(), priority };
      job.callbacks.add(callback);
      job.priority = Math.max(job.priority, priority);
      jobs.set(frame, job);
      run();
      return () => {
        job.callbacks.delete(callback);
        if (!job.callbacks.size && !job.controller) jobs.delete(frame);
      };
    },
    dispose() {
      jobs.forEach((job) => job.controller?.abort());
      jobs.clear();
      cache.clear();
    },
  };
}

const FrameContext = createContext<ReturnType<typeof createPool> | null>(null);

export function SourceFrames({ sourceId, children, clean = false }: { sourceId: number; children: ReactNode; clean?: boolean }) {
  const pool = useMemo(() => createPool(sourceId, clean), [sourceId, clean]);
  useEffect(() => () => pool.dispose(), [pool]);
  return <FrameContext.Provider value={pool}>{children}</FrameContext.Provider>;
}

export function SourceFrame({ frame, mode = "thumbnail", priority = false }: {
  frame: number;
  mode?: "thumbnail" | "compare" | "overlay";
  priority?: boolean;
}) {
  const full = mode !== "thumbnail";
  const pool = useContext(FrameContext)!;
  const box = useRef<HTMLSpanElement>(null);
  const [image, setImage] = useState<{ frame: number; url: string | null }>();
  const [visible, setVisible] = useState(full);
  useEffect(() => {
    if (full || !box.current) return;
    const observer = new IntersectionObserver(([item]) => setVisible(item.isIntersecting), { rootMargin: "70px" });
    observer.observe(box.current);
    return () => observer.disconnect();
  }, [full]);
  useEffect(() => {
    if (!visible) return;
    let url: string | null;
    const unwatch = pool.watch(frame, full ? 2 : priority ? 1 : 0, (blob) => {
      url = blob ? URL.createObjectURL(blob) : null;
      setImage({ frame, url });
    });
    return () => {
      unwatch();
      if (url) URL.revokeObjectURL(url);
      setImage(undefined);
    };
  }, [frame, pool, visible, full, priority]);

  const alt = (pool.clean ? "去字幕第 " : "原片第 ") + frame + " 帧";
  // The video is already paused underneath. Only cover it with a loaded
  // image for this exact frame, never with an empty or stale placeholder.
  if (mode === "overlay") {
    if (image?.frame !== frame || !image.url) return null;
    return <img key={image.url} className="clip-still" src={image.url} alt={alt} draggable={false}
      onLoad={e => { e.currentTarget.style.visibility = "visible"; }}
      onError={() => setImage(current => current === image ? { frame, url: null } : current)} />;
  }
  return (
    <span ref={box} className="clip-frame">
      {image?.frame === frame
        ? image.url
          ? <img src={image.url} alt={alt} className={full ? "object-contain" : "object-cover"} draggable={false} />
          : <span className="inline-flex gap-1 text-xs" role="img" aria-label="读取失败">
              <ImageOff size={16} />{full && "原帧加载失败"}
            </span>
        : full && <LoaderCircle className="animate-spin" size={20} aria-label="正在读取原帧" />}
    </span>
  );
}
