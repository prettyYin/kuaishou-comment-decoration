import { useEffect, useMemo, useState, type CSSProperties } from "react";
import { AudioLines, ChevronDown, Layers, LoaderCircle, Pause, Play, RefreshCw } from "lucide-react";
import { Modal } from "@/components/Modal";
import { Link } from "react-router-dom";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { clipApi, type ClipDetail, type Recommendation, type Recommendations, type GroupCategory, type ShotRange } from "@/lib/clipLab";
import { frameTime, timecode, type Segment } from "./reviewClock";
import { ShotThumbnail } from "./ShotThumbnail";
import type { Preview } from "./usePreview";

const names = { person: "人物推荐", celebrity: "明星推荐", creator: "达人推荐", exclude: "已排除" };
export const groupName = "KOL/KOC推荐";
export const typeTint = {
  kol: { "--group-tint": "hsl(169 79% 47%)" } as CSSProperties,
  one_take: { "--group-tint": "hsl(255 94% 71%)" } as CSSProperties,
};
export const shotRange = (g: ShotRange) => g.first_shot + "~" + g.last_shot;
const score = (s: number | null) => s == null ? "—" : s.toFixed(3);

type Fold = ShotRange & { key: string; kind: "kol" | "action"; tint: CSSProperties; expanded: boolean };
type DisplayGroup = Recommendation & Fold;
export const foldTitle = (g: Fold) => shotRange(g) + (g.kind === "kol" ? " · " + groupName : "");
interface DisplayRow extends Segment {
  shot: number;
  depth: number;
  oneTake?: boolean;
  group?: Fold;
  header?: boolean;
}

function displayRows(segments: Segment[], groups: Fold[], actions: Fold[], takes: ShotRange[]) {
  const oneTakes = new Map(takes.map(t => [t.start_frame, t.end_frame]));
  const parents = new Map(groups.map((g) => [g.first_shot, g]));
  const children = new Map(actions.map((g) => [g.first_shot, g]));
  const rows: DisplayRow[] = [];
  const folds: Fold[] = [];
  function header(g: Fold, depth = 0) {
    folds.push(g);
    rows.push({ start: g.start_frame, end: g.end_frame, length: g.end_frame - g.start_frame,
      excluded: false, shot: g.first_shot, group: g, header: true, depth });
  }
  let parent: Fold | undefined;
  let action: Fold | undefined;
  segments.forEach((s, i) => {
    const shot = i + 1;
    if (!parent || shot > parent.last_shot) parent = parents.get(shot);
    if (parent?.first_shot === shot) header(parent);
    if (parent && !parent.expanded) return;
    if (!action || shot > action.last_shot) {
      action = children.get(shot);
      // When the two ranges coincide, one click should expose the physical shots.
      if (action && parent) {
        action = action.first_shot === parent.first_shot && action.last_shot === parent.last_shot
          ? undefined : { ...action, tint: parent.tint };
      }
    }
    if (action?.first_shot === shot) header(action, parent ? 1 : 0);
    if (action && !action.expanded) return;
    rows.push({ ...s, shot, group: action ?? parent, depth: Number(!!parent) + Number(!!action),
      oneTake: oneTakes.get(s.start) === s.end });
  });
  return { rows, folds, track: rows.filter((r) => !r.header || !r.group?.expanded) };
}

export function useRecommendations({ id, version, cuts }: ClipDetail, blocked: boolean, segments: Segment[]) {
  const { can } = useAuth();
  const [data, setData] = useState<Recommendations>();
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [generation, setGeneration] = useState(0);
  const [expanded, setExpanded] = useState<string[]>([]);
  const toggle = (key: string) => setExpanded((old) =>
    old.includes(key) ? old.filter((v) => v !== key) : [...old, key]);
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
        if (!signal.aborted) setError((e as Error).message || "分组读取失败");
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
  const { groups, visibleGroups, actions, rows, folds, track } = useMemo(() => {
    const indices = new Map(segments.map((s, i) => [s.start, i]));
    indices.set(segments[segments.length - 1].end, segments.length);
    const groups: DisplayGroup[] = (data?.groups ?? []).flatMap((g) => {
      const first = indices.get(g.start_frame);
      const last = indices.get(g.end_frame);
      if (first === undefined || last === undefined) return [];
      const tint = typeTint.kol;
      const key = "kol-" + g.start_frame + "-" + g.end_frame;
      return [{ ...g, first_shot: first + 1, last_shot: last, tint, key, kind: "kol", expanded: expanded.includes(key) }];
    });
    const visibleGroups = groups.filter((g) => g.category !== "exclude");
    const actions: Fold[] = (data?.version === version ? data.actions ?? [] : []).flatMap((g) => {
      const first = indices.get(g.start_frame);
      const last = indices.get(g.end_frame);
      if (first === undefined || last === undefined || last - first !== g.last_shot - g.first_shot + 1) return [];
      // A changed internal cut invalidates the action, even with identical outer boundaries.
      const inner = cuts.slice(g.first_shot - 1, g.last_shot - 1);
      if (inner.some((cut, i) => segments[first + 1 + i].start !== cut)) return [];
      const key = "action-" + g.start_frame + "-" + g.end_frame;
      const tint = { "--group-tint": "var(--accent-1)" } as CSSProperties;
      return [{ ...g, first_shot: first + 1, last_shot: last, tint, key, kind: "action", expanded: expanded.includes(key) }];
    });
    return { groups, visibleGroups, actions, ...displayRows(segments, visibleGroups, actions, data?.version === version ? data.one_takes ?? [] : []) };
  }, [segments, data, expanded, version, cuts]);
  return {
    data, groups, visibleGroups, actions, rows, folds, track, toggle, running, error, pending, blocked,
    canLabel: data?.editable && can(PERMS.CLIP_LAB_ANNOTATE),
    editable: data?.editable && can(PERMS.CLIP_LAB_ANNOTATE) && !blocked && !pending && !running,
    refresh: () => setGeneration((v) => v + 1),
    regroup: () => submit(() => clipApi.regroup(id, version)),
    markTake: (start: number, end: number, enabled: boolean) =>
      submit(() => clipApi.oneTake(id, version, start, end, enabled)),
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

export function GroupLabels({ state, preview, source }: {
  state: GroupState; preview: Preview; source: ClipDetail;
}) {
  const [open, setOpen] = useState(false);
  if (!state.canLabel) return null;
  const { data, error, groups, running, blocked } = state;
  const shot = source.cuts.filter(c => c <= preview.frame).length + 1;
  const first = source.cuts[shot - 2] ?? 0;
  const stop = source.cuts[shot - 1] ?? source.frame_count;
  const isTake = data?.one_takes?.some(t => t.start_frame === first && t.end_frame === stop);
  const inGroup = state.visibleGroups.some(g => shot >= g.first_shot && shot <= g.last_shot);
  const message = blocked ? "切点保存后更新分组" : error || (!data ? "正在读取分组" :
    data.status === "queued" ? "已加入本地分析队列" :
    running ? "本地声纹与口播分析中 · " + data.progress + "%" :
    data.stale ? "切点已改动，仅展示边界仍匹配的段落" :
    data.status === "missing" ? "尚未分析分组" : data.message);
  return <>
    <button className="clip-icon" title="开发者分组标注" aria-label="开发者分组标注" type="button"
      onClick={() => { preview.pause(); setOpen(true); }}><Layers size={16} /></button>
    <Modal open={open} title="开发者分组标注" onClose={() => { preview.pause(); setOpen(false); }}>
    <div className="clip-review clip-groups">
    {message && <div role="status" className="clip-group-message">
      {running && <LoaderCircle size={15} className="animate-spin" />}{message}
      {error && <button type="button" className="clip-link" onClick={state.refresh}>重新读取</button>}
    </div>}
    {!blocked && !inGroup && <div className="flex items-center gap-2 px-4 py-2 text-sm" style={typeTint.one_take}>
      <span>当前第 {shot} 镜</span>
      {isTake && <span className="clip-badge clip-group-tag">一镜到底</span>}
      <button type="button" className="clip-link ml-auto" disabled={!state.editable}
        onClick={() => void state.markTake(first, stop, !isTake)}>
        {isTake ? "取消一镜到底标注" : "标为一镜到底"}
      </button>
    </div>}
    {groups.map((g) => {
      const start = frameTime(source, g.start_frame);
      const end = frameTime(source, g.end_frame);
      const active = preview.frame >= g.start_frame && preview.frame < g.end_frame;
      const playing = active && preview.playing;
      const listen = (at: number) => preview.play(Math.max(0, at - 2000), Math.min(source.duration_ms, at + 2000));
      return <article key={g.start_frame} className="clip-group" data-active={active} style={g.tint}>
        <div className="flex items-center gap-3">
          <button type="button" className="clip-group-poster" onClick={() => { preview.seek(g.start_frame); setOpen(false); }}
            aria-label={"定位" + shotRange(g)}>
            <ShotThumbnail frame={g.start_frame} start={g.start_frame} end={g.start_frame + 1} />
          </button>
          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <strong>{shotRange(g)}</strong>
              {g.person && <span className="truncate">{g.person}</span>}
              <span className="clip-badge clip-group-tag">{g.category === "exclude" ? names.exclude : groupName}</span>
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
            if (!g.expanded) state.toggle(g.key);
            setOpen(false);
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
    {state.editable && !error && data?.status !== "disabled" && data?.status !== "skipped" && <div className="px-4 py-2">
      <button type="button" className="clip-link" onClick={state.regroup}>
        <RefreshCw size={13} />{data?.status === "missing" ? "分析分组" : "按当前切点重新分析"}
      </button>
    </div>}
    </div>
    </Modal>
  </>;
}
