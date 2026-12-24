import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Download, LoaderCircle, Settings2 } from "lucide-react";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { clipApi, type CleanJob, type CloudJob, type ClipDetail } from "@/lib/clipLab";
import { sectionNames } from "./RecommendationList";
import { frameTime, timecode } from "./reviewClock";
import { SourceFrame, SourceFrames } from "./SourceFrame";
import { TrialPlayer, cloudSummary, estimatedCost } from "./TrialPlayer";
import type { Preview } from "./usePreview";
import { Modal } from "@/components/Modal";
import { VolcSettings } from "./VolcSettings";

function isRunning(job: CloudJob) {
  return job.status === "queued" || job.status === "processing";
}

function useCleanJob(source: ClipDetail) {
  const [job, setJob] = useState<CleanJob>();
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
        if (result.version !== version) {
          setError("切点已更新，请刷新");
          return;
        }
        setJob(result);
        if (result.jobs.some(isRunning)) {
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
  async function start(shot: number | null) {
    setPending(true);
    try {
      const next = await clipApi.startClean(id, version, shot);
      setJob(prev => prev && ({ ...prev, jobs: [next, ...prev.jobs.filter(j => j.id !== next.id)] }));
      retry();
    } catch (e) {
      setError(e instanceof Error ? e.message : "去字幕提交失败");
    } finally {
      setPending(false);
    }
  }
  return { job: job?.version === version ? job : undefined, pending, error, retry, start };
}

function CleanDownloads({ job, name }: { job: CloudJob; name: string }) {
  const [busy, setBusy] = useState(false);
  const { showToast } = useToast();
  async function download(full: boolean) {
    setBusy(true);
    try {
      const file = await clipApi.cleanDownload(job.id, full);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(file);
      link.download = name.replace(/\.[^.]+$/, "") + "_火山引擎_" + (job.shot ? "第" + job.shot + "镜" : "整片") + "_" + job.id + (full ? ".mp4" : "_全部镜头.zip");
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
    <button type="button" onClick={() => void download(true)} disabled={busy} title="下载去字幕视频">MP4</button>
    {job.shot == null && <button type="button" onClick={() => void download(false)} disabled={busy}
      title="下载全部去字幕片段及镜头清单">{job.count} 镜 ZIP</button>}
  </div>;
}

// Keep one audio clock and align each muted picture to that clock, even when
// the original is hidden. A frame change never starts another media request.
function useCleanPlayback(source: ClipDetail, preview: Preview, id: number | undefined,
                          onError: () => void) {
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
        aria-label={"火山引擎预览"} onLoadedData={() => setLoaded(url)} onError={onError} />}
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

function progressLabel(job: CloudJob) {
  return job.status === "queued" ? "排队中" : "处理中 " + job.progress + "%";
}

export function CleanMonitor({ source, preview, cut, unsaved, children }: Props) {
  const { can, user } = useAuth();
  const { showToast } = useToast();
  const editable = can(PERMS.CLIP_LAB_EXPORT);
  const admin = user?.roles?.includes("super_admin");
  const { job, pending, error, retry, start } = useCleanJob(source);
  const [settings, setSettings] = useState(false);
  const [cloudOpen, setCloudOpen] = useState(false);
  const [shot, setShot] = useState(1);
  const [whole, setWhole] = useState(false);
  const scope = whole ? null : shot;
  const [showFull, setShowFull] = useState(false);
  const [clip, setClip] = useState<number | "trial" | undefined>(() => {
    const view = new URLSearchParams(location.search).get("view");
    if (view === "propainter" || view === "trial") return "trial";
    if (view === "mediakit") return Number(new URLSearchParams(location.search).get("job")) || undefined;
  });
  const jobs = job?.jobs ?? [];
  const reference = job?.trial?.reference;
  // A historical match is a read-only preview, never the active revision's task.
  const historical = reference && !jobs.some(j => j.id === reference.id) ? reference : undefined;
  const previews = historical ? [...jobs, historical] : jobs;
  const running = jobs.find(isRunning);
  const full = jobs.find(j => j.shot == null && j.status === "ready");
  const single = previews.find(j => j.id === clip && j.status === "ready");
  const trial = clip === "trial" || (reference && single?.id === reference.id) ? job?.trial : null;
  const current = jobs.find(j => j.shot === scope);
  const hasReady = jobs.some(j => j.status === "ready");
  const blocked = current?.blocked || jobs.some(j => j.blocked && j.shot == null);
  const startMs = scope ? frameTime(source, source.cuts[scope-2] ?? 0) : 0;
  const endMs = scope ? frameTime(source, source.cuts[scope-1] ?? source.frame_count) : source.duration_ms;
  const originals = job?.originals ?? [];
  const retained = originals.find(s => scope != null && s.first_shot <= scope && scope <= s.last_shot);
  const keptMs = scope ? 0 : originals.reduce((ms, s) =>
    ms + frameTime(source, s.end_frame) - frameTime(source, s.start_frame), 0);
  const uploadSeconds = Math.max(0, (endMs - startMs - keptMs) / 1000);
  const failed = useCallback(() => {
    setShowFull(false);
    showToast("火山引擎预览加载失败，请重试", "error");
  }, [showToast]);
  const output = useCleanPlayback(source, preview, showFull ? full?.id : undefined, failed);
  const active = showFull && output.ready && cut == null;
  function openSettings() {
    preview.pause();
    setCloudOpen(false);
    setSettings(true);
  }
  function openCloud() {
    if (admin && job && !job.configured && !previews.length) return openSettings();
    preview.pause();
    setShot(source.cuts.filter(n => n <= preview.frame).length + 1);
    setWhole(false);
    setCloudOpen(true);
    retry();
  }
  function watch(item: CloudJob) {
    setCloudOpen(false);
    if (item.shot) setClip(item.id);
    else setShowFull(true);
  }
  return <>
    {settings && <VolcSettings onClose={() => { setSettings(false); retry(); }} />}
    {trial ? <TrialPlayer source={source} trial={trial} shot={trial.shot}
      cloud={trial.reference ?? undefined} initialCloud={!!single}
      initialFrame={preview.frame} onDismiss={() => setClip(undefined)} /> :
    single?.shot && <TrialPlayer source={source} shot={single.shot} cloud={single}
      initialFrame={preview.frame} onDismiss={() => setClip(undefined)} />}
    {cloudOpen && job && <Modal open onClose={() => setCloudOpen(false)}
      title="火山引擎去字幕" subtitle="AI MediaKit · 字幕擦除精细化版">
      <div className="space-y-4 text-sm">
        <p className="truncate font-medium" title={source.original_name}>{source.original_name}</p>
        {editable && <>
          <div className="flex gap-2" role="group" aria-label="处理范围">
            {[shot, null].map(n => <button key={n ?? "full"} type="button" aria-pressed={scope === n}
              className={"flex-1 rounded-xl p-3 " + (scope === n ? "theme-btn-primary" : "theme-btn-secondary")}
              disabled={pending} onClick={() => setWhole(n == null)}>
              {n ? "当前第 " + n + " 镜" : originals.length ? "整片 · 仅普通镜头" : "整片"}</button>)}
          </div>
          {unsaved ? <p>请先保存切点，再提交去字幕任务。</p>
            : retained || uploadSeconds < 0.0001 ? <p className="text-sm theme-text-muted">
              {retained ? sectionNames[retained.kind] : "全部镜头"}保留原字幕和原声，无需上传去字幕。
            </p> : <>
          <p className="text-xs theme-text-muted leading-5">
            {timecode(startMs)} – {timecode(endMs)}　{keptMs > 0 && "跳过已保留原声原字的整段素材，"}
            仅上传 {uploadSeconds.toFixed(2)} 秒静音画面，原声留在本机，完成后合回。检测画面高度 50% 至 92% 的字幕，保留底部 8%。
          </p>
          {!job.configured
            ? <p>{admin ? <button type="button" className="theme-text-accent underline" onClick={openSettings}>
              配置 AI MediaKit 密钥</button> : "请联系管理员配置 AI MediaKit 密钥。"}</p>
            : blocked ? <p className="text-xs theme-text-muted">原任务需要核对，已暂停提交，避免重复计费。</p>
            : (!current || current.status === "failed") && <div className="flex flex-wrap items-center gap-2 justify-between">
              <span className="text-xs theme-text-muted">{current?.resume ? "继续查询已提交的任务。"
                : "本次擦除" + estimatedCost(uploadSeconds)}</span>
              <button type="button" disabled={pending || !!error} className="theme-btn-primary px-4 py-2 rounded-xl disabled:opacity-50"
                onClick={() => void start(scope)}>{pending ? "提交中…" : current?.resume ? "继续查询" : "确认上传并去字幕"}</button>
            </div>}
          </>}
        </>}
        {error && <button className="text-rose-500" type="button" onClick={retry}>{error} · 重试</button>}
        {!!previews.length && <div className="border-t border-[var(--border-subtle)] pt-2 space-y-1">
          {previews.map(item => <div key={item.id} className="flex items-center gap-3 py-1 flex-wrap">
            <span className="mr-auto">{item.shot ? "第 " + item.shot + " 镜" : item.blocked ? "异常任务" : "整片"}
              {item === historical && " · 历史试片"}</span>
            {item.status === "ready" ? <>
              <button type="button" className="theme-text-accent" onClick={() => watch(item)}>预览</button>
              {editable && <CleanDownloads job={item} name={source.original_name} />}
              {item.timing && <span className="w-full theme-text-muted text-xs">{cloudSummary(item)}</span>}
            </> : item.status === "failed"
              ? <span className="text-rose-500 text-xs">{item.error || "处理失败"}</span>
              : <span className="text-xs" role="status">{progressLabel(item)}</span>}
          </div>)}
        </div>}
        <p className="text-xs theme-text-muted leading-5">
          按<a target="_blank" rel="noreferrer" className="underline" href="https://docs.volcengine.com/docs/intelligent-processing/video-tool-billing?lang=zh">精细化版每分钟 1 元</a>估算，实际费用以火山账单为准。总用时含本机处理和传输。
        </p>
      </div>
    </Modal>}
    {source.clean_enabled && cut == null && <div className="clip-clean-bar">
      <div className="clip-view-switch" role="group" aria-label="预览画面">
        <button type="button" aria-pressed={!showFull} onClick={() => setShowFull(false)}>原片</button>
        <button type="button" aria-haspopup="dialog" disabled={!job?.trial}
          title={job?.trial ? "查看本机第 " + job.trial.shot + " 镜试片" : "当前切点版本暂无本机试片"}
          onClick={() => { preview.pause(); setClip("trial"); }}>ProPainter{job?.trial && " · 第 " + job.trial.shot + " 镜"}</button>
        <button type="button" aria-pressed={showFull} aria-haspopup="dialog" onClick={openCloud}
          disabled={!job || (!editable && !previews.length && !admin)}>
          {((showFull && !output.ready) || running) && <LoaderCircle size={12} className="animate-spin" />}
          火山引擎{running ? " · " + progressLabel(running) : hasReady ? " · 已完成" : ""}</button>
      </div>
      {error && <button type="button" className="clip-link" onClick={retry}>{error} · 重试</button>}
      {admin && <button type="button" className="clip-link" onClick={openSettings} aria-label="去字幕配置" title="去字幕配置">
        <Settings2 size={15} />{!job?.configured && "配置"}</button>}
    </div>}
    <button type="button" className="clip-screen" data-view={active ? "clean" : "original"} onClick={() => preview.toggle(cut)}
      aria-label={preview.playing ? "暂停预览" : "播放预览"} disabled={!preview.ready}>
      <span className="clip-input-video">{children}</span>
      <span className="clip-output-video">{output.picture}</span>
    </button>
  </>;
}
