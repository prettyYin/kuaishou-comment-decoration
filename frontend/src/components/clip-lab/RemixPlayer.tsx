import { useEffect, useRef, useState } from "react";
import { LoaderCircle, Pause, Play, StepBack, StepForward, Volume2, VolumeX } from "lucide-react";
import { clipApi } from "@/lib/clipLab";
import { remix, type Plan, type Position } from "@/lib/clipRemix";
import { shotLabel } from "./LibraryPlayer";

export function clock(ms: number) {
  const cs = Math.floor(ms / 10);
  return Math.floor(cs / 6000) + ":" + String(Math.floor(cs / 100) % 60).padStart(2, "0") +
    "." + String(cs % 100).padStart(2, "0");
}

function frameAt(times: number[], value: number) {
  let left = 0, right = times.length;
  while (left + 1 < right) {
    const mid = (left + right) >> 1;
    if (times[mid] <= value + 0.001) left = mid;
    else right = mid;
  }
  return left;
}

type Props = {
  plan: Plan;
  ready?: number;
  previous?: number;
  pinned?: number[];
  selection: Set<number>;
  jump: { row: Position; play?: boolean };
  choose: (row: Position) => void;
};

export function RemixPlayer({ plan, ready, previous, pinned = [], selection, jump, choose }: Props) {
  const left = useRef<HTMLVideoElement>(null);
  const right = useRef<HTMLVideoElement>(null);
  const stop = useRef<number | undefined>(undefined);
  const [ms, setMs] = useState(0);
  const [times, setTimes] = useState<number[]>([]);
  const [playing, setPlaying] = useState(false);
  const [muted, setMuted] = useState(false);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [urls, setUrls] = useState<string[]>([]);
  const total = plan.positions[plan.positions.length - 1].end_ms;
  const current = plan.positions.find(row => row.end_ms > ms) ?? plan.positions[plan.positions.length - 1];
  const active = selection.has(current.start_frame);
  const index = frameAt(times, ms);

  useEffect(() => {
    const ctrl = new AbortController();
    const sources: string[] = [];
    setUrls([]);
    setError("");
    setPlaying(false);
    Promise.all([clipApi.detail(plan.source_id), previous ? remix.preview(previous, ctrl.signal) : clipApi.preview(plan.source_id, ctrl.signal),
      ready ? remix.preview(ready, ctrl.signal) : null]).then(([source, original, changed]) => {
      if (ctrl.signal.aborted) return;
      if (source.version !== plan.version) throw new Error("原片已变化，请重新匹配");
      setTimes(source.frame_times_ms);
      sources.push(URL.createObjectURL(original));
      if (changed) sources.push(URL.createObjectURL(changed));
      setUrls(sources);
    }).catch(e => { if (!ctrl.signal.aborted) setError(e.message || "预览加载失败"); });
    return () => {
      ctrl.abort();
      sources.forEach(url => URL.revokeObjectURL(url));
    };
  }, [plan.source_id, plan.version, ready, previous, retry]);

  function pause() {
    left.current?.pause();
    right.current?.pause();
    if (left.current && right.current) right.current.currentTime = left.current.currentTime;
    if (left.current) setMs(left.current.currentTime * 1000);
    setPlaying(false);
  }
  function play() {
    if (!left.current) return;
    if (right.current) right.current.currentTime = left.current.currentTime;
    Promise.all([left.current.play(), right.current?.play()]).catch(e => {
      if (e.name !== "AbortError") { pause(); setError("视频无法播放，请重新加载"); }
    });
  }
  function seek(value: number) {
    pause();
    stop.current = undefined;
    const at = Math.max(0, Math.min(value, total));
    for (const video of [left.current, right.current]) {
      if (video) video.currentTime = at / 1000;
    }
    setMs(at);
  }

  useEffect(() => {
    if (!urls.length) return;
    seek(jump.row.start_ms + 0.1);
    if (jump.play) {
      stop.current = jump.row.end_ms;
      play();
    }
  }, [jump, urls]);

  useEffect(() => {
    if (!playing) return;
    let raf = 0;
    function sync() {
      const master = left.current, other = right.current;
      if (!master) return;
      const t = master.currentTime;
      setMs(t * 1000);
      if (stop.current !== undefined && t * 1000 >= stop.current) {
        stop.current = undefined;
        pause();
        return;
      }
      if (other && !other.seeking && Math.abs(other.currentTime - t) > 0.06) other.currentTime = t;
      raf = requestAnimationFrame(sync);
    }
    raf = requestAnimationFrame(sync);
    return () => cancelAnimationFrame(raf);
  }, [playing]);

  const button = "rounded-lg h-8 w-8 grid place-items-center hover:bg-[var(--surface-hover)] disabled:opacity-40";
  return <section className="glass-panel rounded-2xl overflow-hidden">
    <header className="flex justify-between flex-wrap items-center px-4 py-3 gap-2 text-sm">
      <h2 className="font-medium">{ready ? "同步对照" : "原片预览"}</h2>
      <span className="theme-text-muted text-xs">{plan.has_audio ? "仅播放原片声音" : "原片无声"} · 原片第 {index} 帧</span>
    </header>
    <div className="flex bg-black/95 relative h-[min(50vh,540px)] min-h-56">
      {error ? <button className="text-sm m-auto text-white/90" onClick={() => setRetry(n => n+1)}>{error} · 重试</button> :
        !urls.length ? <span className="m-auto text-white/75 inline-flex items-center gap-2 text-sm">
          <LoaderCircle className="animate-spin" size={18} />正在载入预览…</span> :
          urls.map((url, i) => <div className="flex-1 min-w-0 relative" key={url}>
            <video className="w-full h-full object-contain" ref={i ? right : left} src={url} playsInline
              muted={Boolean(i) || muted} preload="auto" onPlay={i ? undefined : () => setPlaying(true)}
              onEnded={i ? undefined : pause} onError={() => setError("无法解码预览")} />
            <button className="absolute inset-0" aria-label={(playing ? "暂停" : "播放") + (i ? "替换预览" : "原片")}
              onClick={() => playing ? pause() : play()}>
              <span className="absolute left-2 top-2 text-xs rounded-md py-1 px-2 bg-black/65 text-white">
                {i ? (plan.trial ? "开发对照" : "新成片") : previous ? "上版" : "原片"}
              </span>
            </button>
          </div>)}
    </div>
    <div className="px-4 pt-4 pb-3">
      <div className="relative flex gap-px h-4 rounded overflow-hidden">
        {plan.positions.map(row => <button key={row.start_frame} title={shotLabel(row) + " · " + row.name}
          aria-label={"定位" + shotLabel(row)} style={{ flex: row.end_ms - row.start_ms }}
          className={"min-w-0 hover:opacity-70 " + (pinned.includes(row.start_frame) ? "bg-amber-500" : selection.has(row.start_frame) ?
            "bg-[var(--accent-1)]" : "bg-[var(--border-strong)]")} onClick={() => choose(row)} />)}
        <span className="absolute inset-y-0 w-0.5 bg-white ring-1 ring-black/70 pointer-events-none"
          style={{ left: Math.min(99.8, ms/total*100) + "%" }} />
      </div>
      <input aria-label="播放位置" type="range" min={0} max={total} step="any" className="w-full block mt-1 accent-[var(--accent-1)]"
        disabled={!urls.length} value={Math.min(ms, total)} onChange={e => seek(Number(e.target.value))} />
      <div className="flex items-center gap-1 mt-1 flex-wrap">
        <button className={button} title="上一帧" disabled={!index} onClick={() => seek(times[index-1] + .1)}><StepBack size={16} /></button>
        <button className={button + " theme-btn-primary"} title={playing ? "暂停" : "播放"} disabled={!urls.length}
          onClick={() => playing ? pause() : play()}>{playing ? <Pause size={16} /> : <Play size={16} />}</button>
        <button className={button} title="下一帧" disabled={index >= times.length-1} onClick={() => seek(times[index+1] + .1)}><StepForward size={16} /></button>
        <span className="tabular-nums text-xs ml-1">{clock(ms)} <span className="theme-text-muted">/ {clock(total)}</span></span>
        {plan.has_audio && <button title={muted ? "打开原声" : "静音"} className={button + " ml-auto"}
          onClick={() => setMuted(!muted)}>{muted ? <VolumeX size={16} /> : <Volume2 size={16} />}</button>}
      </div>
      <div className="text-xs mt-3 flex items-center flex-wrap gap-2">
        <strong>{shotLabel(current)}</strong>
        <span className={active ? "theme-text-accent" : "theme-text-muted"}>
          {active ? (ready ? "已替换" : "已选") : "保留"} · {current.name}
        </span>
      </div>
      <p className="text-sm mt-2 leading-6 min-h-6">{current.speech}</p>
    </div>
  </section>;
}
