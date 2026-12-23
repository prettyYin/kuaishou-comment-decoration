import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight, LoaderCircle, Maximize, Minimize, Pause, Play, Repeat2, Scissors, SkipBack, SkipForward, Trash2, Volume2, VolumeX, X } from "lucide-react";
import { GlassCard } from "@/components/GlassCard";
import type { ClipDetail } from "@/lib/clipLab";
import { frameTime, timecode, type Segment } from "./reviewClock";
import { SourceFrame } from "./SourceFrame";
import { OriginalLibrary } from "./OriginalLibrary";
import { CleanMonitor } from "./CleanMonitor";
import { ShotThumbnail } from "./ShotThumbnail";
import type { Preview } from "./usePreview";
import { foldTitle, groupName, shotRange, typeTint, type GroupState } from "./RecommendationList";
import { ShotScript, useShotScript } from "./ScriptPanel";
import { useSoundtrack, type Soundtrack } from "./useSoundtrack";

interface DeckProps {
  source: ClipDetail;
  unsaved: boolean;
  preview: Preview;
  recommendations: GroupState;
  segments: Segment[];
  cut: number | null;
  onInspect: (n: number | null) => void;
  moveCut: (frame: number) => void;
  deleteCut: (frame: number) => void;
}

function Monitor({ preview, source, cut, unsaved, audio }: Pick<DeckProps, "preview" | "source" | "cut" | "unsaved"> & { audio?: HTMLAudioElement }) {
  const box = useRef<HTMLDivElement>(null);
  const [fullscreen, setFullscreen] = useState(false);
  const [muted, setMuted] = useState(false);
  const [volume, setVolume] = useState(0.8);
  const { video, playing, frame, error, ready, url, seek, retry, toggle, onError } = preview;
  const looping = cut != null;
  useEffect(() => {
    const handler = () => setFullscreen(document.fullscreenElement === box.current);
    document.addEventListener("fullscreenchange", handler);
    return () => document.removeEventListener("fullscreenchange", handler);
  }, []);
  useEffect(() => {
    if (video.current) video.current.volume = volume;
    if (audio) {
      audio.muted = muted;
      audio.volume = volume;
    }
  }, [volume, video, muted, audio]);

  return (
    <div ref={box} className="clip-monitor glass-panel rounded-2xl" hidden={looping && !playing}>
      <CleanMonitor source={source} preview={preview} cut={cut} unsaved={unsaved}>
        <video ref={video} src={url || undefined} muted={muted || !!audio} preload="auto" playsInline
          aria-label="预览视频" onError={url ? onError : undefined} />
        {!playing && !looping && <SourceFrame frame={frame} mode="overlay" />}
      </CleanMonitor>
      <div className="clip-monitor-tools">
        {!looping && <input type="range" className="clip-slider clip-position" min={0} max={source.frame_count - 1} step={1}
          value={frame} aria-label="定位原片帧" onChange={(e) => seek(e.currentTarget.valueAsNumber)} />}
        <div className="flex items-center gap-1 flex-wrap">
          <button type="button" className="clip-icon" onClick={() => toggle(cut)} disabled={!ready}
            title={playing ? "暂停（空格）" : "播放（空格）"} aria-label={playing ? "暂停" : "播放"}>
            {playing ? <Pause size={16} fill="currentColor" /> : <Play size={16} fill="currentColor" />}
          </button>
          {looping ? <span className="text-xs">切点循环</span> : (
            <>
              <button type="button" className="clip-icon" onClick={() => seek(frame - 1)}
                title="上一帧" aria-label="预览上一帧" disabled={frame === 0}>
                <SkipBack size={14} fill="currentColor" />
              </button>
              <button type="button" className="clip-icon" onClick={() => seek(frame + 1)}
                title="下一帧" aria-label="预览下一帧" disabled={frame === source.frame_count - 1}>
                <SkipForward size={14} fill="currentColor" />
              </button>
            </>
          )}
          <span className="ml-1 text-xs tabular-nums">
            {timecode(frameTime(source, frame))}
            <span className="text-[var(--text-muted)]"> / {timecode(source.duration_ms)}</span>
          </span>
          <span className="flex-1" />
          {error ? (
            <button type="button" onClick={retry} className="clip-link">{error}，重试</button>
          ) : !ready ? (
            <span className="text-xs inline-flex gap-1"><LoaderCircle className="animate-spin" size={14} />正在加载预览</span>
          ) : source.has_audio && (
            <>
              <button type="button" className="clip-icon" onClick={() => {
                if (volume === 0) setVolume(0.8);
                setMuted(!muted && volume > 0);
              }} title="切换静音" aria-label="切换静音">
                {muted || !volume ? <VolumeX size={17} /> : <Volume2 size={17} />}
              </button>
              <input type="range" className="clip-slider clip-volume" min={0} max={1} step={0.05}
                value={muted ? 0 : volume} aria-label="预览音量"
                onChange={(e) => { setMuted(false); setVolume(e.currentTarget.valueAsNumber); }} />
            </>
          )}
          {document.fullscreenEnabled && <button type="button" className="clip-icon" title="切换全屏" aria-label="切换全屏"
            onClick={() => void (fullscreen ? document.exitFullscreen() : box.current?.requestFullscreen())?.catch(() => {})}>
            {fullscreen ? <Minimize size={16} /> : <Maximize size={16} />}
          </button>}
        </div>
      </div>
    </div>
  );
}

function ShotList({ source, preview, onInspect, segments, recommendations: state, sound }: DeckProps & { sound: Soundtrack }) {
  const list = useRef<HTMLDivElement>(null);
  const script = useShotScript({ source, preview, state, segments, sound });
  const at = Math.round(frameTime(source, preview.frame));
  const active = state.rows.findIndex((s) => s.end > preview.frame && !(s.header && s.group?.expanded));
  const activeRow = state.rows[active];
  const currentLine = script.byRow[active]?.find((l) => at >= l.start && at < l.end)?.index;
  const numberWidth = Math.max(String(state.rows.at(-1)?.shot ?? 0).length, 2,
    ...state.folds.map((g) => shotRange(g).length + 0.5)) + "ch";
  useLayoutEffect(() => {
    const el = list.current;
    const row = el?.querySelector<HTMLElement>('[data-active="true"]');
    if (!el || !row) return;
    const reveal = () => {
      const target = row.querySelector<HTMLElement>('.clip-line[aria-current=true], [data-full=true] .clip-phrase[aria-current=true]');
      const focus = target && row.clientHeight > el.clientHeight ? target : row;
      const top = focus.getBoundingClientRect().top - el.getBoundingClientRect().top;
      const height = Math.min(focus.offsetHeight, el.clientHeight);
      if (top < -1 || top + height > el.clientHeight + 1) {
        el.scrollTop += top - (el.clientHeight - height) / 2;
      }
    };
    reveal();
    const observer = new ResizeObserver(reveal);
    observer.observe(el);
    observer.observe(row);
    return () => observer.disconnect();
  }, [activeRow?.start, activeRow?.header, activeRow?.group?.key, currentLine, script.detail, script.ready]);

  return (
    <GlassCard className="clip-shots overflow-hidden">
      <div className="clip-bar clip-shots-bar">
        <h2>镜头列表 <span>{state.track.length}</span></h2>
        {script.hasSpeech && <span className="clip-script-heading">口播稿</span>}
        <span className="clip-format">{source.width} × {source.height} · {Number(source.fps.toFixed(2))} fps</span>
        {(state.visibleGroups.length > 0 || !!state.data?.one_takes.length) &&
          <OriginalLibrary source={source} preview={preview} blocked={state.blocked} />}
        {script.controls}
      </div>
      {script.tools}
      <div ref={list} className="clip-shot-scroll">
        {state.rows.map(({ start, end, length, excluded, group, header, shot, oneTake, depth }, i) => {
          const current = i === active;
          const startMs = frameTime(source, start);
          const endMs = frameTime(source, end);
          const number = header && group ? shotRange(group) : String(shot).padStart(2, "0");
          const title = header && group ? foldTitle(group) : "镜头 " + shot;
          const recommendation = header && group?.kind === "kol";
          const action = header ? (group?.expanded ? "收起" : "展开") : "定位";
          const select = () => header && group ? state.toggle(group.key) : preview.seek(start);
          const playing = preview.playing && preview.frame >= start && preview.frame < end;
          const playLabel = (playing ? "暂停" : "播放") + title;
          return (
            <div className={"clip-shot" + (header ? " clip-group-row" : group ? " clip-child-shot" : "")}
              key={header ? group?.key : start} data-active={current} data-depth={depth} style={oneTake ? typeTint.one_take : group?.tint}>
              <button type="button" className="clip-shot-info" onClick={select}
                aria-expanded={header ? group?.expanded : undefined} aria-label={action + title} aria-current={current}>
                <span className="clip-shot-no" style={{ width: numberWidth }}>{number}</span>
                <span className="clip-shot-thumb">
                  <ShotThumbnail frame={header ? start : start + Math.floor((length - 1) / 2)}
                    start={start} end={header ? start + 1 : end} />
                </span>
              </button>
              <div className="clip-shot-body">
                <div className="clip-shot-head">
                  <button type="button" className="clip-shot-meta" onClick={select}
                    aria-expanded={header ? group?.expanded : undefined}>
                    <span className="tabular-nums">{timecode(startMs)} – {timecode(endMs)}</span>
                    {recommendation && <span className="clip-badge clip-group-tag">{groupName}</span>}
                    {header && group?.selling_point && <strong>{group.selling_point}</strong>}
                    {oneTake && <span className="clip-badge clip-group-tag">一镜到底</span>}
                    {excluded && <span className="clip-badge badge-amber">剔除 {length} 帧</span>}
                    {header && <ChevronRight size={15} className="clip-group-chevron" />}
                  </button>
                  <button type="button" className="clip-icon clip-shot-play" disabled={!preview.ready || sound.loading}
                    title={playLabel} aria-label={playLabel}
                    onClick={() => playing ? preview.pause() : preview.play(startMs, endMs)}>
                    {playing ? <Pause size={13} fill="currentColor" /> : <Play size={13} fill="currentColor" />}
                  </button>
                  <button type="button" className="clip-icon" disabled={start === 0}
                    title={start === 0 ? "首镜没有前置切点" : "检查该镜头的入点"}
                    aria-label={"检查切点 " + start} onClick={() => onInspect(start)}>
                    <Scissors size={15} />
                  </button>
                </div>
                {script.ready && script.byRow[i].length > 0 && <ShotScript
                  lines={script.byRow[i]} source={source} preview={preview} at={current ? at : undefined}
                  lastFrame={end - 1} detail={script.detail} edit={script.edit} loading={sound.loading} />}
              </div>
            </div>
          );
        })}
      </div>
      {script.modal}
    </GlassCard>
  );
}

function CompareFrames({ cut, segments, preview, onInspect, moveCut, deleteCut, source }: DeckProps & { cut: number }) {
  const right = segments.findIndex((s) => s.start === cut);
  const previous = segments[right - 1];
  const next = segments[right];
  if (!previous || !next) return null;
  const from = Math.max(0, cut - 6);
  const until = Math.min(source.frame_count, cut + 6);
  return (
    <>
      {!preview.playing && (
        <div className="clip-pair">
          {[cut - 1, cut].map((frame, i) => (
            <GlassCard key={i} className="clip-pair-item overflow-hidden">
              <div className="clip-bar justify-between">
                <h2>{i === 0 ? "前一镜尾帧" : "下一镜首帧"}</h2>
                <span className="clip-badge badge-slate">{String(frame).padStart(3, "0")}</span>
              </div>
              <SourceFrame frame={frame} mode="compare" />
            </GlassCard>
          ))}
        </div>
      )}
      <div className="flex items-center gap-2 flex-wrap justify-center">
        <button className="clip-button theme-btn-secondary" type="button" disabled={right <= 1}
          onClick={() => onInspect(previous.start)}><ChevronsLeft size={16} />上一切点</button>
        <button className="clip-button theme-btn-secondary" type="button" disabled={previous.length <= 1}
          onClick={() => moveCut(cut - 1)}><ChevronLeft size={16} />前移一帧</button>
        <button className="clip-button theme-btn-secondary" type="button" disabled={next.length <= 1}
          onClick={() => moveCut(cut + 1)}>后移一帧<ChevronRight size={16} /></button>
        <button className="clip-button theme-btn-secondary" type="button" disabled={right >= segments.length - 1}
          onClick={() => onInspect(next.end)}>下一切点<ChevronsRight size={16} /></button>
        <button className="clip-button theme-btn-secondary" type="button" disabled={!preview.ready}
          onClick={() => preview.toggle(cut)} title="循环播放切点前后各半秒">
          <Repeat2 size={16} />{preview.playing ? "结束循环" : "循环播放"}
        </button>
        <button className="clip-button theme-btn-secondary" type="button" onClick={() => deleteCut(cut)}>
          <Trash2 size={15} />删除切点
        </button>
        <button className="clip-button theme-btn-secondary" type="button" title="返回主视图（Esc）" onClick={() => onInspect(null)}>
          <X size={16} />退出对照
        </button>
      </div>
      <GlassCard className="clip-neighbors">
        {Array.from({ length: until - from }, (_, i) => {
          const frame = from + i;
          const allowed = frame > previous.start && frame < next.end;
          return (
            <button key={frame} type="button" aria-current={cut === frame} disabled={!allowed}
              title={allowed ? "将此帧设为下一镜首帧" : "无法跨过相邻切点"}
              aria-label={"切点移至第 " + frame + " 帧"} onClick={() => moveCut(frame)}>
              <SourceFrame frame={frame} />
              <span className="block pt-1 tabular-nums">{String(frame).padStart(3, "0")}</span>
            </button>
          );
        })}
      </GlassCard>
    </>
  );
}

export function ReviewDeck(props: DeckProps) {
  const sound = useSoundtrack(props.preview, props.source.id, props.source.script_enabled && props.cut == null);
  return <>
    <div className={props.cut == null ? "clip-deck" : props.preview.playing ? "clip-loop" : "hidden"}>
      <Monitor preview={props.preview} source={props.source} cut={props.cut} unsaved={props.unsaved} audio={sound.audio} />
      {props.cut == null && <ShotList {...props} sound={sound} />}
    </div>
    {props.cut != null && <CompareFrames {...props} cut={props.cut} />}
  </>;
}
