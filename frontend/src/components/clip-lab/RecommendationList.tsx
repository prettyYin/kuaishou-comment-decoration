import { useEffect, useMemo, useState, type CSSProperties } from "react";
import { AudioLines, ChevronDown, LoaderCircle, Pause, Play, RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { clipApi, type ClipDetail, type Recommendation, type Recommendations, type GroupCategory } from "@/lib/clipLab";
import { frameTime, timecode, type Segment } from "./reviewClock";
import { SourceFrame } from "./SourceFrame";
import type { Preview } from "./usePreview";

const names = { person: "人物推荐", celebrity: "明星推荐", creator: "达人推荐", exclude: "已排除" };
export const groupName = "KOL/KOC推荐";
export const shotRange = (g: Recommendation) => "第 " + g.first_shot + "～" + g.last_shot + " 镜";
const score = (s: number | null) => s == null ? "—" : s.toFixed(3);

type DisplayGroup = Recommendation & { tint: CSSProperties; expanded: boolean };
interface DisplayRow extends Segment {
  shot: number;
  group?: DisplayGroup;
  header?: boolean;
}

function displayRows(segments: Segment[], groups: DisplayGroup[]) {
  const rows: DisplayRow[] = [];
  let next = 0;
  segments.forEach((s, i) => {
    const g = groups[next];
    if (!g || s.start < g.start_frame) {
      rows.push({ ...s, shot: i + 1 });
      return;
    }
    if (s.start === g.start_frame) {
      rows.push({ start: s.start, end: g.end_frame, length: g.end_frame - s.start,
        excluded: false, shot: i + 1, group: g, header: true });
    }
    if (g.expanded) rows.push({ ...s, shot: i + 1, group: g });
    if (s.end === g.end_frame) next++;
  });
  return rows;
}

export function useRecommendations({ id, version }: ClipDetail, blocked: boolean, segments: Segment[]) {
  const { can } = useAuth();
  const [data, setData] = useState<Recommendations>();
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [generation, setGeneration] = useState(0);
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState<number[]>([]);
  const toggle = (start: number) => setExpanded((old) =>
    old.includes(start) ? old.filter((v) => v !== start) : [...old, start]);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number;
    async function refresh() {
      try {
        const result = await clipApi.groups(id, signal);
        if (signal.aborted) return;
        setData(result);
        setError(result.version !== version ? "切点版本已更新，请刷新页面" : "");
        if (["queued", "processing"].includes(result.status)) timer = window.setTimeout(refresh, 1800);
      } catch (e) {
        if (!signal.aborted) setError((e as Error).message || "推荐段读取失败");
      }
    }
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [id, version, generation]);

  async function submit(request: () => Promise<Recommendations>) {
    if (pending || blocked) return;
    setPending(true);
    try {
      setData(await request());
      setError("");
      setGeneration((v) => v + 1);
    } catch (e) {
      setError((e as Error).message || "未能保存，请重试");
    } finally {
      setPending(false);
    }
  }
  const running = data?.status === "processing" || data?.status === "queued";
  const { groups, visibleGroups, rows, track } = useMemo(() => {
    const indices = new Map(segments.map((s, i) => [s.start, i]));
    indices.set(segments[segments.length - 1].end, segments.length);
    const groups: DisplayGroup[] = (data?.groups ?? []).flatMap((g, i) => {
      const first = indices.get(g.start_frame);
      const last = indices.get(g.end_frame);
      if (first === undefined || last === undefined) return [];
      const hue = [169, 29, 218, 333, 100][i] ?? (i * 137.508) % 360;
      const tint = { "--group-tint": "hsl(" + hue + " 79% 47%)" } as CSSProperties;
      return [{ ...g, first_shot: first + 1, last_shot: last, tint, expanded: expanded.includes(g.start_frame) }];
    });
    const visibleGroups = groups.filter((g) => g.category !== "exclude");
    const rows = displayRows(segments, visibleGroups);
    return { groups, visibleGroups, rows, track: rows.filter((r) => !r.header || !r.group?.expanded) };
  }, [segments, data, expanded]);
  return {
    data, groups, visibleGroups, rows, track, toggle, running, error, open, setOpen, pending, blocked,
    visible: data?.status !== "disabled",
    editable: data?.editable && can(PERMS.CLIP_LAB_ANNOTATE) && !blocked && !pending && !running,
    refresh: () => setGeneration((v) => v + 1),
    regroup: () => submit(() => clipApi.regroup(id, version)),
    label: (g: Recommendation, category: GroupCategory | null, person: string) =>
      submit(() => clipApi.labelGroup(id, version, g, category, person)),
  };
}

export type GroupState = ReturnType<typeof useRecommendations>;

function LabelForm({ group, state }: { group: Recommendation; state: GroupState }) {
  const [category, setCategory] = useState<GroupCategory | "">(group.category || "");
  const [person, setPerson] = useState(group.person || "");
  const changed = category !== (group.category || "") || person.trim() !== (group.person || "");
  return <form className="flex items-center gap-2 flex-wrap" onSubmit={(event) => {
    event.preventDefault();
    void state.label(group, category || null, person);
  }}>
    <select aria-label="开发者标注类别" value={category} onChange={(e) => setCategory(e.target.value as GroupCategory | "")}>
      <option value="">自动候选</option>
      {Object.entries(names).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
    </select>
    {category && category !== "exclude" && <input aria-label="推荐人姓名" value={person} maxLength={64}
      placeholder="姓名（可选）" onChange={(e) => setPerson(e.target.value)} />}
    <button type="submit" className="clip-link" disabled={!changed || state.pending}>保存分组标注</button>
  </form>;
}

export function RecommendationList({ state, preview, source }: {
  state: GroupState; preview: Preview; source: ClipDetail;
}) {
  const { data, error, groups, running, blocked } = state;
  const message = blocked ? "切点保存后更新分组" : error || (!data ? "正在读取推荐段" :
    data.status === "queued" ? "已加入本地分析队列" :
    running ? "本地声纹与口播分析中 · " + data.progress + "%" :
    data.stale ? "切点已改动，仅展示边界仍匹配的段落" :
    data.status === "missing" ? "尚未分析推荐段" : data.message);
  return <div className="clip-shot-scroll clip-groups">
    {message && <div role="status" className="clip-group-message">
      {running && <LoaderCircle size={15} className="animate-spin" />}{message}
      {error && <button type="button" className="clip-link" onClick={state.refresh}>重新读取</button>}
    </div>}
    {groups.map((g) => {
      const start = frameTime(source, g.start_frame);
      const end = frameTime(source, g.end_frame);
      const active = preview.frame >= g.start_frame && preview.frame < g.end_frame;
      const playing = active && preview.playing;
      const listen = (at: number) => preview.play(Math.max(0, at - 2000), Math.min(source.duration_ms, at + 2000));
      return <article key={g.start_frame} className="clip-group" data-active={active} style={g.tint}>
        <div className="flex items-center gap-3">
          <button type="button" className="clip-group-poster" onClick={() => preview.seek(g.start_frame)}
            aria-label={"定位" + shotRange(g)}>
            <SourceFrame frame={g.start_frame} priority />
          </button>
          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <strong>{shotRange(g)}</strong>
              <span className="clip-badge clip-group-tag">{g.category === "exclude" ? names.exclude : groupName}</span>
              {g.person && <span className="truncate">{g.person}</span>}
            </div>
            <div className="mt-1 text-xs text-[var(--text-muted)] tabular-nums">
              {timecode(start)} – {timecode(end)} · {((end - start) / 1000).toFixed(2)} 秒
            </div>
          </div>
        </div>
        <div className="flex gap-x-4 gap-y-1 flex-wrap items-center">
          <button className="clip-button theme-btn-secondary" type="button" disabled={!preview.ready}
            onClick={() => playing ? preview.pause() : preview.play(start, end)}>
            {playing ? <Pause size={13} /> : <Play size={13} />}{playing ? "暂停" : "播放整段"}
          </button>
          <button className="clip-link" type="button" disabled={!preview.ready} onClick={() => listen(start)}>听起点前后</button>
          <button className="clip-link" type="button" disabled={!preview.ready} onClick={() => listen(end)}>听终点前后</button>
          {g.category !== "exclude" && <button type="button" className="clip-link" onClick={() => {
            if (!g.expanded) state.toggle(g.start_frame);
            preview.seek(g.start_frame);
            state.setOpen(false);
          }}>查看子片段</button>}
        </div>
        <details>
          <summary><AudioLines size={14} />判断依据{g.matches.length > 0 && " · 发现相似片段"}
            {g.category && " · 已标注"}<ChevronDown size={14} /></summary>
          <div className="clip-group-evidence">
            <p>{g.cues.join(" · ")} · 人声占比 {Math.round(g.speech_ratio * 100)}%</p>
            <p>口播转写（可能有误）<br />「{g.opening}」 … 「{g.closing}」</p>
            <p className="tabular-nums">声纹相似度 · 入点 {score(g.start_score)}　段内中位 {score(g.inner_score)}　出点 {score(g.end_score)}<br />
              第二模型复核 · 入点 {score(g.start_check)}　出点 {score(g.end_check)}</p>
            <p>相似度越高，音色越接近。人物身份仅采用开发者标注。</p>
            {g.matches.map((m) => <Link key={m.source_id + "-" + m.first_shot} to={"/clip-lab/review/" + m.source_id}
              className="block truncate text-[var(--accent-1)]" title={m.original_name}>
              相似片段 · 第 {m.first_shot}～{m.last_shot} 镜 · {m.original_name}
            </Link>)}
            {state.editable && <LabelForm key={g.category + "-" + g.person} group={g} state={state} />}
          </div>
        </details>
      </article>;
    })}
    {state.editable && !error && <div className="px-4 py-2">
      <button type="button" className="clip-link" onClick={state.regroup}>
        <RefreshCw size={13} />{data?.status === "missing" ? "分析推荐段" : "按当前切点重新分析"}
      </button>
    </div>}
  </div>;
}
