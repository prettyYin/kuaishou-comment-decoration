import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Download, LoaderCircle, WandSparkles } from "lucide-react";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { clipApi, type CleanJob, type CleanVersion, type ClipDetail } from "@/lib/clipLab";
import { frameTime } from "./reviewClock";
import { SourceFrame, SourceFrames } from "./SourceFrame";
import { TrialPlayer } from "./TrialPlayer";
import type { Preview } from "./usePreview";

const views = { original: "原片", clean: "去字幕", compare: "左右对照", versions: "新旧对比" } as const;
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
    setJob(state => state?.version === version ? state : undefined);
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

function edition(item: CleanVersion) {
  return item.engine === "temporal-migan-v2" ? "V2" : item.engine === "migan-ocr-v1.1" ? "V1.1"
    : item.engine === "migan-ocr-v1" ? "V1" : "#" + item.id;
}

function CleanDownloads({ job, name, revision, compare }: {
  job: CleanVersion;
  name: string;
  revision: number;
  compare: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const { showToast } = useToast();
  async function download(full: boolean) {
    setBusy(true);
    try {
      const file = await clipApi.cleanDownload(job.id, full);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(file);
      link.download = name.replace(/\.[^.]+$/, "") + "_去字幕_" + edition(job) + "_切点" + revision + "_" + job.id + (full ? ".mp4" : "_全部镜头.zip");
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
    {compare && <span>{edition(job)}</span>}
    <button type="button" onClick={() => void download(true)} disabled={busy} title={"下载 " + edition(job) + " 原分辨率去字幕成片"}>整片</button>
    <button type="button" onClick={() => void download(false)} disabled={busy}
      title={"下载 " + edition(job) + " 全部去字幕片段及镜头清单"}>{job.count} 镜 ZIP</button>
  </div>;
}

// Keep one audio clock and align each muted picture to that clock, even when
// the original is hidden. A frame change never starts another media request.
function useCleanPlayback(source: ClipDetail, preview: Preview, id: number | undefined,
                          pane: "旧版" | "去字幕", onError: () => void) {
  const [file, setFile] = useState<{ id: number; url: string }>();
  const [loaded, setLoaded] = useState("");
  const video = useRef<HTMLVideoElement>(null);
  const { playing, frame, video: original } = preview;
  const url = file?.id === id ? file?.url : undefined;
  const ready = !!url && url === loaded;

  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    let objectUrl = "";
    clipApi.cleanPreview(id, controller.signal).then(blob => {
      if (controller.signal.aborted) return;
      objectUrl = URL.createObjectURL(blob);
      setFile({ id, url: objectUrl });
    }).catch(() => {
      if (!controller.signal.aborted) onError();
    });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      setFile(undefined);
      setLoaded("");
    };
  }, [id, onError]);

  useLayoutEffect(() => {
    const el = video.current;
    if (!el || !ready || !original.current) return;
    if (playing) {
      const now = original.current.currentTime;
      if (el.paused || Math.abs(now - el.currentTime) > .045) el.currentTime = now;
      if (el.paused) void el.play().catch((e: Error) => {
        if (e.name !== "AbortError") onError();
      });
    } else {
      el.pause();
      el.currentTime = (frameTime(source, frame) + frameTime(source, frame + 1)) / 2000;
    }
  }, [ready, playing, frame, original, source, onError]);

  return {
    ready,
    picture: id && <>
      {url && <video key={url} ref={video} muted playsInline src={url}
        aria-label={pane + "预览"} onLoadedData={() => setLoaded(url)} onError={onError} />}
      {ready && !playing &&
        <SourceFrames sourceId={id} clean><SourceFrame frame={frame} mode="overlay" /></SourceFrames>}
    </>,
  };
}

interface Props {
  source: ClipDetail;
  preview: Preview;
  cut: number | null;
  unsaved: boolean;
  children: ReactNode;
}

function VersionPicker({ versions, selected, change, old }: {
  versions: CleanVersion[];
  selected: CleanVersion;
  change: (id: number) => void;
  old: boolean;
}) {
  if (versions.length < 2) return null;
  return <select className="clip-version" aria-label={old ? "对比旧版" : "去字幕版本"}
    title={old ? "切换左侧旧版，下载右侧新版" : "切换预览与下载版本"}
    value={selected.id} onChange={event => change(Number(event.target.value))}>
    {versions.map(item => <option key={item.id} value={item.id}>
      {edition(item)}{versions.some(v => v.id !== item.id && v.engine === item.engine) ? " #" + item.id : ""}
    </option>)}
  </select>;
}

export function CleanMonitor({ source, preview, cut, unsaved, children }: Props) {
  const { can } = useAuth();
  const { showToast } = useToast();
  const editable = can(PERMS.CLIP_LAB_EXPORT);
  const { job, pending, error, retry, start } = useCleanJob(source);
  const versions = job?.versions ?? [];
  const [view, setView] = useState<View>(() => {
    const mode = new URLSearchParams(location.search).get("view");
    return mode === "compare" || mode === "versions" ? mode : "original";
  });
  const [selected, setSelected] = useState<number>();
  const [trialOpen, setTrialOpen] = useState(() => new URLSearchParams(location.search).get("view") === "trial");
  const [baseline, setBaseline] = useState<number>();
  const older = versions.slice(1);
  const mode: View = view === "versions" && !older.length ? "compare" : view;
  const current = mode === "versions" ? versions[0] : versions.find(v => v.id === selected) ?? versions[0];
  const prior = older.find(v => v.id === baseline) ?? older[0];
  const failed = useCallback(() => {
    setView("original");
    showToast("去字幕预览加载失败，请重试", "error");
  }, [showToast]);
  const right = useCleanPlayback(source, preview, mode !== "original" ? current?.id : undefined, "去字幕", failed);
  const left = useCleanPlayback(source, preview, mode === "versions" ? prior?.id : undefined, "旧版", failed);
  const loading = !!current && mode !== "original" && (!right.ready || (mode === "versions" && !left.ready));
  const active = current && !loading && cut == null ? mode : "original";
  const running = pending || job?.status === "queued" || job?.status === "processing";
  return <>
    {trialOpen && job?.trial && <TrialPlayer source={source} trial={job.trial} initialFrame={preview.frame}
      onDismiss={() => setTrialOpen(false)} />}
    {source.clean_enabled && cut == null && (editable || job || error) &&
      <div className="clip-clean-bar">
        {current && <>
          <div className="clip-view-switch" role="group" aria-label="预览画面">
            {(Object.keys(views) as View[]).map(key =>
              (key !== "versions" || !!prior) && <button key={key} type="button"
                aria-pressed={mode === key} onClick={() => setView(key)}>
                {loading && key === mode && <LoaderCircle size={12} className="animate-spin" />}{views[key]}
              </button>)}
            {job?.trial && <button type="button" className="clip-trial-entry" aria-haspopup="dialog"
              title={`第 ${job.trial.shot} 镜 · V1 / V2 / ProPainter`}
              onClick={() => { preview.pause(); setTrialOpen(true); }}>三版对比</button>}
          </div>
          {mode === "versions" && prior
            ? <VersionPicker versions={older} selected={prior} change={setBaseline} old />
            : <VersionPicker versions={versions} selected={current} change={id => {
              setSelected(id);
              if (mode === "original") setView("clean");
            }} old={false} />}
          {editable && !unsaved && <CleanDownloads job={current} name={source.original_name}
            revision={source.version} compare={mode === "versions"} />}
        </>}
        {error ? <button type="button" className="clip-link" onClick={retry}>{error} · 重试</button>
          : running ? <span role="status" className="inline-flex items-center gap-2">
              <LoaderCircle size={14} className="animate-spin" />
              {pending ? "正在提交" : job?.status === "queued" ? "去字幕排队中" : "正在去字幕 " + job?.progress + "%"}
            </span> : (job?.status !== "ready" || job.can_upgrade) && <>
              {job?.error && <span role="alert">{job.error}</span>}
              {editable && <button type="button" className="clip-link" disabled={unsaved || job === undefined} onClick={start}>
                <WandSparkles size={14} />{job?.status === "failed" ? "重试去字幕" : current ? "生成新版" : "自动去字幕"}
              </button>}
            </>}
      </div>}
    <button type="button" className="clip-screen" data-view={active} onClick={() => preview.toggle(cut)}
      aria-label={preview.playing ? "暂停预览" : "播放预览"} disabled={!preview.ready}>
      <span className="clip-input-video">{children}</span>
      <span className="clip-prior-video">{left.picture}</span>
      <span className="clip-output-video">{right.picture}</span>
      {(active === "compare" || active === "versions") && current && <>
        <span className="clip-view-label">{active === "versions" && prior ? "旧版 · " + edition(prior) : "原片"}</span>
        <span className="clip-view-label">{active === "versions" ? "新版 · " : "去字幕 · "}{edition(current)}</span>
      </>}
    </button>
  </>;
}
