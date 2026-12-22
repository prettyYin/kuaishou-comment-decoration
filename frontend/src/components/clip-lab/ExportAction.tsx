import { useEffect, useRef, useState } from "react";
import { Download, FileArchive, LoaderCircle, RotateCw } from "lucide-react";
import { Modal } from "@/components/Modal";
import { clipApi, type ClipDetail, type ClipExport } from "@/lib/clipLab";

interface Props {
  source: ClipDetail;
  count: number;
  disabled: boolean;
  pause: () => void;
}

export function ExportAction({ source, count, disabled, pause }: Props) {
  const [open, setOpen] = useState(false);
  const [pending, setPending] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [job, setJob] = useState<ClipExport>();
  const [error, setError] = useState("");
  const [version, setVersion] = useState(0);
  const total = useRef(count);
  const running = job?.status === "queued" || job?.status === "processing";
  const old = version !== source.version;

  useEffect(() => {
    if (!job || !running || error) return;
    let active = true;
    const handle = setTimeout(() => {
      clipApi.exportStatus(job.id)
        .then((result) => { if (active) setJob(result); })
        .catch((err: Error) => { if (active) setError(err.message); });
    }, 1200);
    return () => {
      active = false;
      clearTimeout(handle);
    };
  }, [running, job, error]);

  async function start() {
    setJob(undefined);
    setPending(true);
    setError("");
    setVersion(source.version);
    total.current = count;
    try {
      setJob(await clipApi.startExport(source.id, source.version));
    } catch (err) {
      setError(err instanceof Error ? err.message : "导出提交失败");
    } finally {
      setPending(false);
    }
  }

  async function download() {
    if (!job) return;
    setDownloading(true);
    setError("");
    try {
      const blob = await clipApi.downloadExport(job.id);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = source.original_name.replace(/\.[^.]+$/, "") + "_拆片_v" + version + ".zip";
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 30000);
    } catch (err) {
      setError(err instanceof Error ? err.message : "下载失败");
    } finally {
      setDownloading(false);
    }
  }

  return <>
    <button className="clip-button theme-btn-secondary" type="button"
      disabled={!running && (disabled || !count || pending)}
      title={!count ? "所有片段均不足 4 帧" : "导出已保存的切点版本"}
      onClick={() => {
        pause();
        setOpen(true);
        if (!running && (!job || old)) void start();
      }}>
      {running || pending ? <LoaderCircle className="animate-spin" size={16}/> : <Download size={16}/>}
      {running ? "导出中 " + job.progress + "%" : job?.status === "ready" && !old ? "下载试导出" : "试导出"}
    </button>
    <Modal open={open} onClose={() => setOpen(false)} title="试导出" subtitle={source.original_name}>
      <div className="space-y-4 text-sm">
        <div className="flex gap-3 items-center">
          <FileArchive size={30} className="text-[var(--accent-1)]" />
          <div>
            <div className="font-semibold">{total.current} 个独立视频 · 版本 {version}</div>
            <div className="text-xs text-[var(--text-muted)] mt-1">ZIP 含 MP4 和片段清单，自动剔除 1～3 帧独立残片</div>
          </div>
        </div>
        {old && <p className="text-[var(--tone-amber-text)]">当前标注已变更，此任务使用修改前的切点。完成后可重新导出。</p>}
        {(running || pending) && (
          <div role="status" className="space-y-2">
            <div className="flex justify-between">
              <span>{pending ? "提交中" : job?.status === "queued" ? "等待处理" : "正在生成片段"}</span>
              <span className="tabular-nums">{job?.progress ?? 0}%</span>
            </div>
            <div className="h-1.5 rounded-full bg-[var(--surface-hover)] overflow-hidden">
              <div className="h-full bg-[var(--accent-1)]" style={{ width: (job?.progress ?? 0) + "%" }} />
            </div>
          </div>
        )}
        {(job?.status === "failed" || error) && (
          <p role="alert" className="text-[var(--tone-rose-text)]">{error || job?.error || "导出失败"}</p>
        )}
        <div className="flex justify-end flex-wrap gap-2">
          <button type="button" className="theme-btn-secondary rounded-xl px-4 py-2 cursor-pointer" onClick={() => setOpen(false)}>关闭</button>
          {job?.status === "ready" && (
            <button type="button" className="theme-btn-primary inline-flex items-center gap-2 rounded-xl px-4 py-2 cursor-pointer"
              disabled={downloading} onClick={() => void download()}>
              {downloading ? <LoaderCircle className="animate-spin" size={16} /> : <Download size={16} />}下载 ZIP
            </button>
          )}
          {((error && job?.status !== "ready") || job?.status === "failed") && (
            <button type="button" className="theme-btn-primary inline-flex items-center gap-2 rounded-xl px-4 py-2 cursor-pointer"
              onClick={() => running ? setError("") : void start()}>
              <RotateCw size={16} />重试
            </button>
          )}
        </div>
      </div>
    </Modal>
  </>;
}
