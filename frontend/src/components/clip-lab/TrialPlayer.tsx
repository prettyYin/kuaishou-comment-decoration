import { useEffect, useRef, useState } from "react";
import { Download, LoaderCircle, Maximize, Pause, Play, SkipBack, SkipForward, Volume2, VolumeX, X } from "lucide-react";
import { clipApi, type CleanTrial, type CloudJob, type ClipDetail } from "@/lib/clipLab";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { frameAt, frameTime, timecode } from "./reviewClock";

function duration(seconds: number) {
  const s = Math.round(seconds);
  return s >= 60 ? Math.floor(s / 60) + " 分 " + s % 60 + " 秒" : s + " 秒";
}

// MediaKit Pro uses the entire output duration when no time filter is provided.
export function estimatedCost(seconds: number) {
  const amount = seconds / 60;
  return amount < .005 ? "不足 ¥0.01" : "约 ¥" + amount.toFixed(2);
}

export function cloudSummary({ timing }: CloudJob) {
  if (!timing) return "";
  return [
    timing.cloud_s != null && "云端 " + duration(timing.cloud_s),
    timing.total_s != null && "总用时 " + duration(timing.total_s),
    timing.duration_s != null && "费用" + estimatedCost(timing.duration_s),
  ].filter(Boolean).join("　");
}

interface Props {
  source: ClipDetail;
  shot: number;
  trial?: CleanTrial;
  cloud?: CloudJob;
  initialCloud?: boolean;
  initialFrame: number;
  onDismiss: () => void;
}

function DetailZoom({ video }: { video: HTMLVideoElement }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const point = useRef({ x: .5, y: .5 });
  useEffect(() => {
    const el = canvas.current!;
    const ctx = el.getContext("2d");
    if (!ctx) return;
    function draw() {
      if (video.readyState < 2) return;
      const { x, y } = point.current;
      const w = video.videoWidth, h = video.videoHeight;
      if (el.width !== w || el.height !== h) {
        el.width = w;
        el.height = h;
      }
      ctx!.drawImage(video, x*w/2, y*h/2, w/2, h/2, 0, 0, w, h);
    }
    function pan(event: PointerEvent) {
      const rect = el.getBoundingClientRect();
      point.current.x = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
      point.current.y = Math.min(1, Math.max(0, (event.clientY - rect.top) / rect.height));
      draw();
    }
    let callback = 0;
    function update() {
      draw();
      callback = video.requestVideoFrameCallback(update);
    draw();
    }
    update();
    video.addEventListener("seeked", draw);
    el.addEventListener("pointermove", pan);
    return () => {
      video.cancelVideoFrameCallback(callback);
      video.removeEventListener("seeked", draw);
      el.removeEventListener("pointermove", pan);
    };
  }, [video]);
  return <canvas ref={canvas} aria-hidden="true" title="移动指针查看细节" />;
}

function useTrialMedia(enabled: boolean, source: ClipDetail, cloudId?: number) {
  const video = useRef<HTMLVideoElement>(null);
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    let file = "";
    const request = cloudId ? clipApi.cleanPreview(cloudId, controller.signal)
      : clipApi.cleanTrial(source.id, source.version, controller.signal);
    request.then(blob => {
      if (controller.signal.aborted) return;
      file = URL.createObjectURL(blob);
      setUrl(file);
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    });
    return () => {
      controller.abort();
      if (file) URL.revokeObjectURL(file);
    };
  }, [enabled, source.id, source.version, cloudId, attempt]);
  return { video, url, failed, setFailed, retry() {
    setUrl("");
    setFailed(false);
    setAttempt(n => n + 1);
  } };
}

export function TrialPlayer({ source, shot, trial, cloud, initialCloud, initialFrame, onDismiss }: Props) {
  const { can } = useAuth();
  const dialog = useRef<HTMLDialogElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const local = useTrialMedia(!!trial, source);
  const remote = useTrialMedia(!!cloud, source, cloud?.id);
  const [useCloud, setUseCloud] = useState(initialCloud ?? !trial);
  const active = useCloud ? remote : local;
  const { video, url, failed, setFailed } = active;
  const [muted, setMuted] = useState(false);
  const [zoom, setZoom] = useState(false);
  const [playing, setPlaying] = useState(false);
  const start = source.cuts[shot-2] ?? 0;
  const end = source.cuts[shot-1] ?? source.frame_count;
  const last = end - start - 1;
  const [frame, setFrame] = useState(() => initialFrame >= start && initialFrame < end ? initialFrame - start : 0);
  const ratio = source.width / source.height;
  const engine = useCloud ? "AI MediaKit" : "ProPainter";
  const label = engine + " · 第 " + shot + " 镜";

  useEffect(() => {
    const box = dialog.current!;
    box.showModal();
    panel.current?.focus();
    return () => box.close();
  }, []);

  function ms(offset: number) {
    return frameTime(source, start + offset) - frameTime(source, start);
  }

  function current() {
    const t = (video.current?.currentTime ?? 0) * 1000 + frameTime(source, start);
    return Math.min(last, frameAt(source, t) - start);
  }

  function seek(target: number) {
    const next = Math.max(0, Math.min(last, target));
    setPlaying(false);
    const time = (ms(next) + ms(next + 1)) / 2000;
    for (const item of [local.video.current, remote.video.current]) {
      if (!item) continue;
      item.pause();
      if (item.readyState && Math.abs(item.currentTime - time) > .0005) item.currentTime = time;
    }
    setFrame(next);
  }

  function switchTo(next: boolean) {
    if (next === useCloud) return;
    seek(playing ? current() : frame);
    setUseCloud(next);
  }

  function toggle() {
    const item = video.current;
    if (!item) return;
    if (!item.paused) seek(current());
    else {
      if (frame === last) seek(0);
      void item.play().catch((e: Error) => { if (e.name !== "AbortError") setFailed(true); });
    }
  }

  const unavailable = !url || failed;
  return <dialog ref={dialog} className="clip-trial" aria-modal="true" aria-label={label}
    onCancel={onDismiss} onKeyDown={e => {
      if (unavailable || e.altKey || e.metaKey || e.ctrlKey) return;
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        e.preventDefault();
        seek((playing ? current() : frame) + (e.key === "ArrowRight" ? 1 : -1));
      } else if (e.key === " " && !(e.target instanceof HTMLButtonElement)) {
        e.preventDefault();
        if (!e.repeat) toggle();
      }
    }}>
    <div ref={panel} className="clip-trial-panel" tabIndex={-1}>
      <header>
        {trial && cloud ? <>
          <h2>第 {shot} 镜</h2>
          <div className="clip-view-switch" role="group" aria-label="切换同帧试片">
            <button type="button" aria-pressed={!useCloud} onClick={() => switchTo(false)}>ProPainter</button>
            <button type="button" aria-pressed={useCloud} onClick={() => switchTo(true)}>AI MediaKit</button>
          </div>
        </> : <h2>{label}</h2>}
        {url && can(PERMS.CLIP_LAB_EXPORT) && <a href={url} className="clip-icon" title="下载当前试片"
          aria-label="下载当前试片" download={source.original_name.replace(/\.[^.]+$/, "") + "_第" + shot + "镜_" + engine + ".mp4"}>
          <Download size={15} /></a>}
        <button type="button" className="clip-icon" aria-label="关闭试片" onClick={onDismiss}><X size={17} /></button>
      </header>
      <div className="clip-trial-stage">
        {failed ? <button type="button" className="clip-link" onClick={active.retry}>试片加载失败，点击重试</button>
          : !url && <LoaderCircle className="animate-spin" aria-label="正在加载试片" />}
        <button type="button" className="clip-trial-film"
            style={{ width: `min(100%, ${ratio * 100}cqh)`, aspectRatio: ratio, display: unavailable ? "none" : undefined }}
            aria-label={playing ? "暂停试片" : "播放试片"} onClick={toggle}>
            {[local, remote].map((media, index) => media.url && <video ref={media.video} key={index}
              style={{ display: media === active ? "block" : "none" }} src={media.url} playsInline
              muted={muted || media !== active} onError={() => media.setFailed(true)}
              onLoadedMetadata={e => { e.currentTarget.currentTime = (ms(frame) + ms(frame+1)) / 2000; }}
              onTimeUpdate={() => { if (playing && media === active) setFrame(current()); }}
              onPlay={() => { if (media === active) setPlaying(true); }}
              onEnded={() => { if (media === active) seek(last); }} />)}
            {zoom && video.current && <DetailZoom video={video.current} />}
        </button>
      </div>
      <footer>
        <input type="range" className="clip-slider" min={0} max={last} step={1} aria-label="试片进度" disabled={unavailable}
          value={frame} onChange={e => seek(e.currentTarget.valueAsNumber)} />
        <div className="clip-trial-controls">
          <button type="button" className="clip-icon" disabled={unavailable} aria-label={playing ? "暂停" : "播放"} onClick={toggle}>
            {playing ? <Pause size={16} /> : <Play size={16} fill="currentColor" />}
          </button>
          <button type="button" className="clip-icon" aria-label="试片上一帧" disabled={unavailable || frame === 0}
            onClick={() => seek((playing ? current() : frame)-1)}><SkipBack size={14} /></button>
          <button type="button" className="clip-icon" aria-label="试片下一帧" disabled={unavailable || frame === last}
            onClick={() => seek((playing ? current() : frame)+1)}><SkipForward size={14} /></button>
          <span>{timecode(ms(frame))} / {timecode(ms(last+1))}</span>
          <span className="ml-auto" />
          <button type="button" className="clip-trial-zoom" aria-label="放大细节"
            title="放大两倍，移动指针查看同一位置" aria-pressed={zoom}
            disabled={unavailable || !("requestVideoFrameCallback" in HTMLVideoElement.prototype)}
            onClick={() => setZoom(!zoom)}>2× 细节</button>
          <button type="button" className="clip-icon" aria-label="试片静音" onClick={() => setMuted(!muted)}>
            {muted ? <VolumeX size={16} /> : <Volume2 size={16} />}</button>
          {document.fullscreenEnabled && <button type="button" className="clip-icon" aria-label="试片全屏"
            onClick={() => void (document.fullscreenElement === panel.current
              ? document.exitFullscreen() : panel.current?.requestFullscreen())?.catch(() => {})}><Maximize size={15} /></button>}
        </div>
        {useCloud && cloud?.timing && <div className="clip-trial-stats" title="总用时含本机准备和传输。费用按精细化版每分钟 1 元估算，实际以账单为准。">
          <span>AI MediaKit</span><span>{cloudSummary(cloud)}</span>
        </div>}
        {!useCloud && trial && <div className="clip-trial-stats">
          <span>{trial.device?.replace("NVIDIA GeForce ", "") || "ProPainter"} · {trial.input_width} × {trial.input_height}</span>
          <span>推理 {duration(trial.times.inference)}　总用时 {duration(trial.times.total)}</span>
        </div>}
      </footer>
    </div>
  </dialog>;
}
