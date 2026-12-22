import { memo, useEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, Plus, Scissors, ZoomIn, ZoomOut } from "lucide-react";
import { GlassCard } from "@/components/GlassCard";
import type { ClipDetail } from "@/lib/clipLab";
import { groupName, shotRange, type GroupState } from "./RecommendationList";
import { frameAt, frameTime, timecode, type Segment } from "./reviewClock";
import { SourceFrame } from "./SourceFrame";

const Strip = memo(function Strip({ source, tiles, segments }: Pick<TimelineProps, "source" | "segments"> & { tiles: number }) {
  return (
    <div className="clip-tiles" aria-hidden="true">
      {segments.map(({ start, end }) => {
        const left = frameTime(source, start);
        const span = frameTime(source, end) - left;
        const fraction = span / source.duration_ms;
        const count = Math.min(end - start, Math.max(1, Math.round(fraction * tiles)));
        return <div key={start} className="flex min-w-0 shrink-0 overflow-hidden" style={{ width: fraction * 100 + "%" }}>
          {Array.from({ length: count }, (_, i) =>
            <SourceFrame key={i} frame={frameAt(source, left + (i + 0.5) * span / count)} />
          )}
        </div>;
      })}
    </div>
  );
});

interface TimelineProps {
  source: ClipDetail;
  segments: Segment[];
  frame: number;
  cut: number | null;
  onSeek: (n: number) => void;
  onInspect: (n: number) => void;
  onAdd: () => void;
  recommendations: GroupState;
}

export function ReviewTimeline({ source, segments, frame, cut, onSeek, onInspect, onAdd, recommendations }: TimelineProps) {
  const { track: visible, visibleGroups, toggle, setOpen } = recommendations;
  const expanded = visibleGroups.filter((g) => g.expanded);
  function toggleGroup(start: number) {
    toggle(start);
    setOpen(false);
    onSeek(start);
  }
  const track = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(880);
  const [zoom, setZoom] = useState(1);
  const current = cut ?? frame;
  const elapsed = frameTime(source, current);
  const fraction = elapsed / source.duration_ms;
  const atCut = segments.some((s) => s.start === current);
  const totalWidth = zoom * width;
  const tiles = Math.max(1, Math.min(source.frame_count, 42, Math.round(totalWidth / 85)));
  const ticks = Math.max(2, Math.floor(totalWidth / 88));
  const maxZoom = Math.max(1, Math.min(32, Math.ceil(source.frame_count / 16)));

  useEffect(() => {
    if (!track.current) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(track.current);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const el = track.current;
    if (!el || zoom === 1) return;
    const x = fraction * totalWidth;
    if (x < el.scrollLeft || x > el.scrollLeft + width - 2) el.scrollLeft = x - width / 2;
  }, [fraction, width, zoom, totalWidth]);

  return (
    <GlassCard className="clip-timeline overflow-hidden">
      <div className="clip-bar flex-wrap">
        <h2>精读时间轴</h2>
        <div className="flex items-center gap-1">
          <button type="button" className="clip-icon" disabled={zoom <= 1}
            title="缩小时间轴" aria-label="缩小时间轴" onClick={() => setZoom(Math.max(1, Math.floor(zoom / 2)))}>
            <ZoomOut size={16} />
          </button>
          <span className="text-xs text-[var(--text-muted)] tabular-nums">{zoom}×</span>
          <button type="button" className="clip-icon" disabled={zoom >= maxZoom}
            title="放大时间轴" aria-label="放大时间轴" onClick={() => setZoom(Math.min(maxZoom, zoom * 2))}>
            <ZoomIn size={16} />
          </button>
        </div>
        <div className="ml-auto flex flex-wrap gap-2 items-center">
          <button type="button" className="clip-button theme-btn-secondary" disabled={current === 0}
            onClick={() => onSeek(current - 1)} title="上一帧（←）">
            <ChevronLeft size={16} />上一帧
          </button>
          <button type="button" className="clip-button theme-btn-secondary" disabled={current >= source.frame_count - 1}
            onClick={() => onSeek(current + 1)} title="下一帧（→）">
            下一帧<ChevronRight size={16} />
          </button>
          <button type="button" className="clip-button theme-btn-primary" disabled={atCut}
            onClick={onAdd} title={atCut ? "已在镜头起点" : "在当前帧前添加切点（S）"}>
            <Plus size={16} />添加切点
          </button>
        </div>
      </div>
      <div className="clip-tracks">
        <div className="clip-track-labels">
          <span>视频轨</span>
          <span>镜头轨</span>
          {expanded.length > 0 && <span>推荐段</span>}
        </div>
        <div ref={track} className="clip-scroll">
          <div className="clip-track" style={{ width: zoom * 100 + "%" }}>
            <div className="clip-ruler" aria-hidden="true">
              {Array.from({ length: ticks + 1 }, (_, i) => (
                <span key={i} style={{
                  left: (i / ticks * 100) + "%",
                  transform: "translateX(" + (i === 0 ? 0 : i === ticks ? -100 : -50) + "%)",
                }}>
                  {timecode(source.duration_ms * i / ticks, source.duration_ms / ticks < 1000)}
                </span>
              ))}
            </div>
            <Strip source={source} tiles={tiles} segments={visible} />
            <input type="range" aria-label="时间轴定位" min={0} max={source.duration_ms} step={1}
              value={Math.round(elapsed)} className="clip-scrub" onChange={(event) =>
                onSeek(frameAt(source, event.currentTarget.valueAsNumber))} />
            <div className="clip-track-segments">
              {visible.map(({ start, end, excluded, shot, group, header }) => {
                const offset = frameTime(source, start) / source.duration_ms;
                const size = frameTime(source, end) / source.duration_ms - offset;
                const label = header && group ? groupName + " · " + shotRange(group)
                  : "镜头 " + String(shot).padStart(2, "0") + (excluded ? " · 剔除" : "");
                return (
                  <button key={start} className={"clip-interval" + (excluded ? " short" : group ? " clip-recommendation" : "")}
                    style={{ ...group?.tint, left: offset * 100 + "%", width: size * 100 + "%" }}
                    type="button" title={label} aria-label={(header ? "展开" : "定位到") + label}
                    aria-expanded={header ? false : undefined}
                    aria-current={start <= current && current < end}
                    onClick={() => header ? toggleGroup(start) : onSeek(start)}>
                    {header ? (size * totalWidth >= 160 ? "› " + label : groupName)
                      : size * totalWidth >= 55 ? label : size * totalWidth >= 20 ? shot : ""}
                  </button>
                );
              })}
            </div>
            {expanded.length > 0 && <div className="clip-track-segments">
              {expanded.map((g) => {
                const start = frameTime(source, g.start_frame);
                const size = (frameTime(source, g.end_frame) - start) / source.duration_ms;
                const text = groupName + " · " + shotRange(g);
                return <button type="button" className="clip-interval clip-recommendation" key={g.start_frame}
                  style={{ ...g.tint, left: start / source.duration_ms * 100 + "%", width: size * 100 + "%" }}
                  title={"收起" + text} aria-expanded aria-label={"收起" + text} aria-current={current >= g.start_frame && current < g.end_frame}
                  onClick={() => toggleGroup(g.start_frame)}>
                  {size * totalWidth > 176 ? "收起 " + text : groupName}
                </button>;
              })}
            </div>}
            <div className="clip-needle" style={{ left: (fraction * 100) + "%" }} />
            {visible.slice(1).map(({ start }) => (
              <button key={start} type="button" className="clip-marker" aria-pressed={cut === start}
                style={{ left: frameTime(source, start) / source.duration_ms * 100 + "%" }}
                onClick={() => onInspect(start)} title={"对比切点 · 第 " + start + " 帧"}
                aria-label={"对比切点 " + start}>
                <Scissors size={12} />
              </button>
            ))}
          </div>
        </div>
      </div>
    </GlassCard>
  );
}
