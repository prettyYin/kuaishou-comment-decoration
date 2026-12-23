import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { clipApi } from "@/lib/clipLab";
import { ApiError } from "@/lib/api";
import { useToast } from "@/components/Toast";

interface Item {
  file: File;
  state: "pending" | "running" | "error" | "done" | "duplicate" | "cancelled";
  percent: number;
  error?: string;
  uploadId?: number;
}

interface Batch {
  destination: "benchmark" | "material";
  id: string;
  product: string;
  spuId: number;
  brandId: number;
  items: Item[];
}

interface Queue {
  batch: Batch | null;
  busy: boolean;
  submit: (files: File[], brandId: number, spuId: number, product: string, destination: Batch["destination"]) => string;
  cancel: (index: number) => void;
  retry: (index: number) => void;
  dismiss: () => void;
}

const Context = createContext<Queue | null>(null);
export function useClipUploads() {
  const queue = useContext(Context);
  if (!queue) throw new Error("找不到上传队列");
  return queue;
}

// Keep the queue mounted across navigation to the frame review page.
export function ClipUploadQueue({ children }: { children: ReactNode }) {
  const [batch, setBatch] = useState<Batch | null>(null);
  const [busy, setBusy] = useState(false);
  const active = useRef<Batch | null>(null);
  const running = useRef(false);
  const { showToast } = useToast();

  useEffect(() => () => { active.current = null; }, []);
  useEffect(() => {
    if (!busy) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [busy]);

  function render(value: Batch) {
    setBatch({ ...value, items: value.items.map(item => ({ ...item })) });
  }

  async function process(value: Batch) {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    try {
      while (active.current === value) {
        const item = value.items.find(x => x.state === "pending");
        if (!item) break;
        item.state = "running";
        render(value);
        try {
          const upload = item.uploadId
            ? await clipApi.progress(item.uploadId)
            : await clipApi.beginUpload(value.brandId, value.spuId, value.id, item.file, value.destination);
          item.uploadId = upload.upload_id;
          const received = new Set(upload.received);
          const count = Math.ceil(item.file.size / upload.chunk_size);
          for (let n = 0; n < count; n++) {
            if (active.current !== value) return;
            if (!received.has(n)) {
              const start = n * upload.chunk_size;
              await clipApi.uploadPart(upload.upload_id, n, item.file.slice(start, start + upload.chunk_size));
            }
            item.percent = Math.floor((n + 1) / count * 99);
            render(value);
          }
          if (active.current !== value) return;
          const result = await clipApi.complete(upload.upload_id);
          item.state = result.duplicate ? "duplicate" : "done";
          item.percent = 100;
        } catch (error) {
          if (error instanceof ApiError && [404, 410].includes(error.status)) item.uploadId = undefined;
          item.error = error instanceof Error ? error.message : "上传失败";
          item.state = "error";
        }
        if (active.current === value) render(value);
      }
      if (active.current === value) {
        const failed = value.items.filter(x => x.state === "error").length;
        const added = value.items.filter(x => x.state === "done").length;
        const dup = value.items.filter(x => x.state === "duplicate").length;
        showToast(`新导入 ${added} 条，复用 ${dup} 条${failed ? `，失败 ${failed} 条` : ""}`, failed ? "warning" : "success");
      }
    } finally {
      running.current = false;
      setBusy(false);
    }
  }
  function submit(files: File[], brandId: number, spuId: number, product: string, destination: Batch["destination"]) {
    if (running.current) throw new Error("上批文件仍在上传");
    const value: Batch = {
      id: crypto.randomUUID(), brandId, spuId, product, destination,
      items: files.map(file => ({ file, percent: 0, state: "pending" })),
    };
    active.current = value;
    render(value);
    void process(value);
    return value.id;
  }
  function cancel(index: number) {
    const value = active.current;
    if (value?.items[index]?.state !== "pending") return;
    value.items[index].state = "cancelled";
    render(value);
  }
  function retry(index: number) {
    const value = active.current;
    if (!value || value.items[index]?.state !== "error") return;
    Object.assign(value.items[index], { state: "pending", error: undefined });
    render(value);
    void process(value);
  }
  function dismiss() {
    if (running.current) return;
    active.current = null;
    setBatch(null);
  }
  return <Context.Provider value={{ batch, busy, submit, cancel, retry, dismiss }}>{children}</Context.Provider>;
}
