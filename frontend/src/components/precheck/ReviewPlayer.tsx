import { useEffect, useRef, useState, type RefObject } from "react";
import { Maximize, Pause, Play, Volume2, VolumeX } from "lucide-react";
import { time, type Row } from "@/lib/precheck";

export function ReviewPlayer({ blob, video, markers, selected, onSelect }: {
  blob: Blob; video: RefObject<HTMLVideoElement | null>; markers: Row[];
  selected?: Pick<Row,"start"|"end">; onSelect: (r: Row) => void;
}) {
  const [playing, setPlaying] = useState(false);
  const [duration, setDuration] = useState(0);
  const [now, setNow] = useState(0);
  const [muted, setMuted] = useState(false);
  const [error, setError] = useState(false);
  const activeTime = useRef(0);
  useEffect(() => {
    const v = video.current!;
    const url = URL.createObjectURL(blob);
    v.src = url;
    setError(false);
    setPlaying(false);
    setDuration(0);
    setNow(0);
    return () => { v.pause(); v.removeAttribute("src"); URL.revokeObjectURL(url); };
  }, [blob, video]);
  useEffect(() => {
    activeTime.current = selected ? selected.start + Math.min(.12, (selected.end-selected.start)/2) : 0;
    const v = video.current;
    if (v && v.readyState >= 1) {
      v.pause();
      v.currentTime = activeTime.current;
    }
  }, [selected?.start, selected?.end, video, blob]);

  function play() {
    const v = video.current;
    if (v) {
      if (v.paused) void v.play().catch(() => {});
      else v.pause();
    }
  }
  const pct = duration ? 100*now/duration : 0;
  return <>
    <div className="pc-stage">
      <video ref={video} playsInline muted={muted} onClick={play}
        onLoadedMetadata={e => { setDuration(e.currentTarget.duration); e.currentTarget.currentTime = activeTime.current; }}
        onTimeUpdate={e => setNow(e.currentTarget.currentTime)} onError={() => setError(true)}
        onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} />
      {error && <span className="absolute p-5 text-sm text-white">浏览器无法预览，请使用 H.264 编码的 MP4</span>}
    </div>
    <div className="px-4 pb-3">
      <div className="relative my-3 h-6 flex items-center">
        <div className="h-1 w-full rounded-full bg-[var(--border-strong)]">
          <div className="h-full rounded-full bg-[var(--accent-1)]" style={{width: pct+"%"}} />
        </div>
        <input aria-label="播放进度" type="range" min="0" max={duration || 1} step=".01" value={now}
          className="absolute w-full h-4 cursor-pointer opacity-0" onChange={e => { video.current!.currentTime = Number(e.target.value); }} />
        <span className="pointer-events-none absolute w-3 h-3 bg-[var(--accent-1)] rounded-full -translate-x-1/2" style={{left: pct+"%"}} />
        {duration > 0 && markers.map(r => <button type="button" key={r.id} title={time(r.start)+" · "+r.text}
          aria-label={"定位到 " + r.text} onClick={() => onSelect(r)}
          style={{ left: (100*r.start/duration)+"%", backgroundColor: r.hits.some(h => h.level==="high") ? "#fb546d" : "#f6ac34" }}
          className="absolute -translate-x-1/2 -top-1 w-2 h-2 rounded-sm rotate-45 hover:scale-150" />)}
      </div>
      <div className="flex gap-4 items-center">
        <button title={playing ? "暂停" : "播放"} onClick={play}>
          {playing ? <Pause size={19} fill="currentColor"/> : <Play size={18} fill="currentColor"/>}
        </button>
        <span className="text-xs tabular-nums mr-auto">{time(now)}<span className="theme-text-muted"> / {time(duration)}</span></span>
        <button title={muted ? "取消静音" : "静音"} onClick={() => setMuted(!muted)}>{muted ? <VolumeX size={18}/> : <Volume2 size={18}/>}</button>
        <button title="全屏" onClick={() => video.current?.requestFullscreen()}><Maximize size={17}/></button>
      </div>
    </div>
  </>;
}
