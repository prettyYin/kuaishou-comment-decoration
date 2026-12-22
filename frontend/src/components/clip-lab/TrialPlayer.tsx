import { useEffect, useRef, useState } from "react";
import { LoaderCircle, Maximize, Pause, Play, SkipBack, SkipForward, Volume2, VolumeX, X } from "lucide-react";
import { clipApi, type CleanTrial, type ClipDetail } from "@/lib/clipLab";
import { timecode } from "./reviewClock";

type View = "comparison" | "shot";

function duration(seconds: number) {
  const s = Math.round(seconds);
  return s >= 60 ? Math.floor(s / 60) + " 分 " + s % 60 + " 秒" : s + " 秒";
}

interface Props {
  source: ClipDetail;
  trial: CleanTrial;
  initialFrame: number;
  onDismiss: () => void;
}

// All three close-ups come from the same decoded video frame, including on seek.
function DetailZoom({ video }: { video: HTMLVideoElement }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const el = canvas.current!;
    const ctx = el.getContext("2d");
    if (!ctx) return;
    let x = .5, y = .5;
    function draw() {
      if (video.readyState < 2) return;
      const w = video.videoWidth, h = video.videoHeight / 3;
      if (el.width !== w || el.height !== h * 3) {
        el.width = w;
        el.height = h * 3;
      }
      for (let i = 0; i < 3; i++) {
        ctx!.drawImage(video, x*w/2, i*h + y*h/2, w/2, h/2, 0, i*h, w, h);
      }
    }
    function pan(event: PointerEvent) {
      const rect = el.getBoundingClientRect();
      x = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
      y = Math.min(1, Math.max(0, (event.clientY - rect.top) * 3 / rect.height)) % 1;
      draw();
    }
    let callback = 0;
    function update() {
      draw();
      callback = video.requestVideoFrameCallback(update);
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
  return <canvas ref={canvas} aria-hidden="true" title="移动指针，同步查看三版细节" />;
}

// The three crops share one encoded frame and audio clock. Keep this short
// trial independent of the source timeline and any in-progress cut edits.
export function TrialPlayer({ source, trial, initialFrame, onDismiss }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const video = useRef<HTMLVideoElement>(null);
  const [view, setView] = useState<View>("comparison");
  const [media, setMedia] = useState<Partial<Record<View, string>>>({});
  const [failed, setFailed] = useState(false);
  const [muted, setMuted] = useState(false);
  const [zoom, setZoom] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [frame, setFrame] = useState(() =>
    initialFrame >= trial.start_frame && initialFrame < trial.end_frame ? initialFrame - trial.start_frame : 0);
  const last = trial.end_frame - trial.start_frame - 1;
  const urls = useRef(new Set<string>());
  const url = media[view];
  const compare = view === "comparison";
  const ratio = source.width / (compare ? 3 * trial.height : source.height);
  const labels = [trial.baseline === "migan-ocr-v1" ? "V1" : "V1.1", "V2", "V3 · ProPainter"];

  useEffect(() => {
    const box = dialog.current!;
    const files = urls.current;
    box.showModal();
    panel.current?.focus();
    return () => {
      box.close();
      files.forEach(file => URL.revokeObjectURL(file));
      files.clear();
    };
  }, []);

  useEffect(() => {
    if (url) return;
    const controller = new AbortController();
    clipApi.cleanTrial(source.id, source.version, view, controller.signal).then(blob => {
      if (controller.signal.aborted) return;
      const file = URL.createObjectURL(blob);
      urls.current.add(file);
      setMedia(all => ({ ...all, [view]: file }));
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    });
    return () => controller.abort();
  }, [source.id, source.version, view, attempt, url]);

  function current() {
    return Math.min(last, Math.floor((video.current?.currentTime ?? 0) * trial.fps + 0.0001));
  }

  function seek(target: number) {
    const item = video.current;
    if (!item) return;
    const next = Math.max(0, Math.min(last, target));
    item.pause();
    setPlaying(false);
    item.currentTime = (next + 0.5) / trial.fps;
    setFrame(next);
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

  function switchTo(next: View) {
    if (next === view) return;
    if (playing) seek(current());
    setPlaying(false);
    setFailed(false);
    setZoom(false);
    setView(next);
  }

  const unavailable = !url || failed;
  return <dialog ref={dialog} className="clip-trial" aria-modal="true" aria-label="三版修复对比"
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
        <h2>第 {trial.shot} 镜</h2>
        <div className="clip-view-switch">
          <button type="button" aria-pressed={compare} onClick={() => switchTo("comparison")}>三版局部对比</button>
          <button type="button" aria-pressed={!compare} onClick={() => switchTo("shot")}>V3 完整画面</button>
        </div>
        <button type="button" className="clip-icon" aria-label="关闭试片" onClick={onDismiss}><X size={17} /></button>
      </header>
      <div className="clip-trial-stage">
        {failed ? <button type="button" className="clip-link" onClick={() => {
          setMedia(all => ({ ...all, [view]: undefined }));
          setFailed(false);
          setAttempt(n => n + 1);
        }}>试片加载失败，点击重试</button> : !url ? <LoaderCircle className="animate-spin" aria-label="正在加载试片" /> :
          <button type="button" className="clip-trial-film" style={{ width: `min(100%, ${ratio * 100}cqh)`, aspectRatio: ratio }}
            aria-label={playing ? "暂停试片" : "播放试片"} onClick={toggle}>
            <video ref={video} key={url} src={url} playsInline muted={muted} onError={() => setFailed(true)}
              onLoadedMetadata={() => seek(frame)} onTimeUpdate={() => { if (playing) setFrame(current()); }}
              onPlay={() => setPlaying(true)} onEnded={() => { setPlaying(false); setFrame(last); }} />
            {compare && zoom && video.current && <DetailZoom video={video.current} />}
            {compare && labels.map((label, index) =>
              <span key={label} style={{ top: `calc(${index*100/3}% + 7px)` }}>{label}</span>)}
          </button>}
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
          <span>{timecode(frame*1000/trial.fps)} / {timecode((last+1)*1000/trial.fps)}</span>
          <span className="ml-auto" />
          {compare && <button type="button" className="clip-trial-zoom" aria-label="同步放大细节"
            title="放大两倍，移动指针查看同一位置" aria-pressed={zoom}
            disabled={unavailable || !("requestVideoFrameCallback" in HTMLVideoElement.prototype)}
            onClick={() => setZoom(!zoom)}>2× 细节</button>}
          <button type="button" className="clip-icon" aria-label="试片静音" onClick={() => setMuted(!muted)}>
            {muted ? <VolumeX size={16} /> : <Volume2 size={16} />}</button>
          {document.fullscreenEnabled && <button type="button" className="clip-icon" aria-label="试片全屏"
            onClick={() => void (document.fullscreenElement === panel.current
              ? document.exitFullscreen() : panel.current?.requestFullscreen())?.catch(() => {})}><Maximize size={15} /></button>}
        </div>
        <div className="clip-trial-stats">
          <span>ProPainter · {trial.input_width} × {trial.input_height}</span>
          <span>推理 {duration(trial.times.inference)}　总用时 {duration(trial.times.total)}</span>
        </div>
      </footer>
    </div>
  </dialog>;
}
