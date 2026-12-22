import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Download, LoaderCircle, WandSparkles } from "lucide-react";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { clipApi, type CleanJob, type ClipDetail } from "@/lib/clipLab";
import { frameTime } from "./reviewClock";
import { SourceFrame, SourceFrames } from "./SourceFrame";
import type { Preview } from "./usePreview";

const views = { original: "原片", clean: "去字幕", compare: "左右对照" } as const;
type View = keyof typeof views;

function useCleanJob(source: ClipDetail) {
  const [job, setJob] = useState<CleanJob | null>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [pending, setPending] = useState(false);
  const { id, version, clean_enabled } = source;
  useEffect(() => {
    if (!clean_enabled) return;
    const controller = new AbortController();
    let timer = 0;
    setJob(undefined);
    setError("");
    async function poll() {
      try {
        const result = await clipApi.cleanStatus(id, controller.signal);
        if (controller.signal.aborted) return;
        if (result && result.version !== version) {
          setError("切点已更新，请刷新");
          return;
        }
        setJob(result);
        if (result?.status === "queued" || result?.status === "processing") {
          timer = window.setTimeout(poll, 2500);
        }
      } catch {
        if (!controller.signal.aborted) setError("读取去字幕状态失败");
      }
    }
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [id, version, clean_enabled, attempt]);

  const retry = () => setAttempt(n => n + 1);
  async function start() {
    setPending(true);
    try {
      await clipApi.startClean(id, version);
      retry();
    } catch (e) {
      setError(e instanceof Error ? e.message : "去字幕提交失败");
    } finally {
      setPending(false);
    }
  }
  return { job: job && job.version !== version ? undefined : job, pending, error, retry, start };
}

function CleanDownloads({ job, name }: { job: CleanJob; name: string }) {
  const [busy, setBusy] = useState(false);
  const { showToast } = useToast();
  async function download(full: boolean) {
    setBusy(true);
    try {
      const file = await clipApi.cleanDownload(job.id, full);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(file);
      link.download = name.replace(/\.[^.]+$/, "") + "_去字幕_v" + job.version + (full ? ".mp4" : "_全部镜头.zip");
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    } catch (e) {
      showToast(e instanceof Error ? e.message : "下载失败", "error");
    } finally {
      setBusy(false);
    }
  }
  return <div className="clip-clean-files">
    {busy ? <LoaderCircle size={13} className="animate-spin" /> : <Download size={13} />}
    <button type="button" onClick={() => void download(true)} disabled={busy} title="下载原分辨率去字幕成片">整片</button>
    <button type="button" onClick={() => void download(false)} disabled={busy}
      title="下载全部去字幕片段及镜头清单">{job.count} 镜 ZIP</button>
  </div>;
}

// The original clock drives the timeline, audio, cut loops and both pictures.
function useCleanPlayback(source: ClipDetail, preview: Preview, id?: number) {
  const [view, setView] = useState<View>("original");
  const [url, setUrl] = useState("");
  const [loaded, setLoaded] = useState(false);
  const video = useRef<HTMLVideoElement>(null);
  const { showToast } = useToast();
  const { playing, frame, video: original } = preview;
  const requested = view !== "original";

  useEffect(() => {
    setView(id && new URLSearchParams(location.search).get("view") === "compare" ? "compare" : "original");
    setLoaded(false);
    setUrl("");
  }, [id]);
  useEffect(() => {
    if (!id || !requested) return;
    const controller = new AbortController();
    let file = "";
    clipApi.cleanPreview(id, controller.signal).then(blob => {
      if (controller.signal.aborted) return;
      file = URL.createObjectURL(blob);
      setUrl(file);
    }).catch(() => {
      if (!controller.signal.aborted) {
        setView("original");
        showToast("去字幕预览加载失败，请重试", "error");
      }
    });
    return () => {
      controller.abort();
      if (file) URL.revokeObjectURL(file);
      setLoaded(false);
      setUrl("");
    };
  }, [id, requested, showToast]);

  useLayoutEffect(() => {
    const el = video.current;
    if (!el || !loaded || !original.current) return;
    if (playing) {
      const now = original.current.currentTime;
      if (el.paused || Math.abs(now - el.currentTime) > .055) el.currentTime = now;
      if (el.paused) void el.play().catch(() => {});
    } else {
      el.pause();
      el.currentTime = (frameTime(source, frame) + frameTime(source, frame + 1)) / 2000;
    }
  }, [loaded, playing, frame, original, source]);

  return {
    view, setView, loading: requested && !loaded,
    picture: url && <video ref={video} className="clip-clean-video" muted playsInline src={url}
      aria-label="去字幕预览" onLoadedData={() => setLoaded(true)}
      onError={() => { setView("original"); showToast("去字幕预览解码失败", "error"); }} />,
  };
}

interface Props {
  source: ClipDetail;
  preview: Preview;
  cut: number | null;
  unsaved: boolean;
  children: ReactNode;
}

export function CleanMonitor({ source, preview, cut, unsaved, children }: Props) {
  const { can } = useAuth();
  const editable = can(PERMS.CLIP_LAB_EXPORT);
  const { job, pending, error, retry, start } = useCleanJob(source);
  const ready = job?.status === "ready";
  const { view, setView, picture, loading } = useCleanPlayback(source, preview, ready ? job.id : undefined);
  const active = ready && !loading && cut == null ? view : "original";
  return <>
    {source.clean_enabled && cut == null && (editable || job || error) &&
      <div className="clip-clean-bar">
        {error ? <button type="button" className="clip-link" onClick={retry}>{error} · 重试</button>
          : ready ? <>
            <div className="clip-view-switch" role="group" aria-label="预览画面">
              {(Object.keys(views) as View[]).map(key =>
                <button key={key} type="button" aria-pressed={view === key} onClick={() => setView(key)}>
                  {loading && key === view && <LoaderCircle size={12} className="animate-spin" />}{views[key]}
                </button>)}
            </div>
            {editable && !unsaved && <CleanDownloads job={job} name={source.original_name} />}
          </> : job?.status === "processing" || job?.status === "queued" || pending ?
            <span role="status" className="inline-flex items-center gap-2">
              <LoaderCircle size={14} className="animate-spin" />
              {pending ? "正在提交" : job?.status === "queued" ? "去字幕排队中" : "正在去字幕 " + job?.progress + "%"}
            </span> : <>
              {job?.error && <span role="alert">{job.error}</span>}
              {editable && <button type="button" className="clip-link" disabled={unsaved || job === undefined} onClick={start}>
                <WandSparkles size={14} />{job?.status === "failed" ? "重试去字幕" : "自动去字幕"}
              </button>}
            </>}
      </div>}
    <button type="button" className="clip-screen" data-view={active} onClick={() => preview.toggle(cut)}
      aria-label={preview.playing ? "暂停预览" : "播放预览"} disabled={!preview.ready}>
      <span className="clip-input-video">{children}</span>
      <span className="clip-output-video">
        {picture}
        {ready && active !== "original" && !preview.playing &&
          <SourceFrames sourceId={job.id} clean><SourceFrame frame={preview.frame} mode="overlay" /></SourceFrames>}
      </span>
      {active === "compare" && <><span className="clip-view-label">原片</span><span className="clip-view-label">去字幕</span></>}
    </button>
  </>;
}
