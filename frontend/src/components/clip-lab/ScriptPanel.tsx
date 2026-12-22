import { useEffect, useRef, useState } from "react";
import { Check, Copy, Download, LoaderCircle, Pause, PencilLine, Play } from "lucide-react";
import { Modal } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { clipApi, type AudioTrack, type ClipDetail, type ClipScript, type ScriptLine } from "@/lib/clipLab";
import { shotRange, type GroupState } from "./RecommendationList";
import { frameAt, frameTime, timecode, type Segment } from "./reviewClock";
import type { Preview } from "./usePreview";
import type { Soundtrack } from "./useSoundtrack";

interface Props {
  source: ClipDetail;
  state: GroupState;
  preview: Preview;
  segments: Segment[];
  sound: Soundtrack;
}

function srtTime(ms: number) {
  return new Date(Math.max(0, Math.round(ms))).toISOString().slice(11, 23).replace(".", ",");
}

const words = (line: ScriptLine) => line.edit ?? line.text;
const origin = { audio: "语音识别", matched: "语音与字幕匹配", confirmed: "已校对", screen: "画面文案" };

export function ScriptPanel({ source, preview, state, segments, sound }: Props) {
  const { can } = useAuth();
  const editable = can(PERMS.CLIP_LAB_ANNOTATE);
  const { showToast } = useToast();
  const [data, setData] = useState<ClipScript>();
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [copy, setCopy] = useState(false);
  const [scope, setScope] = useState("all");
  const [editing, setEditing] = useState<number>();
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [editError, setEditError] = useState("");
  const list = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number;
    async function load() {
      try {
        const result = await clipApi.script(source.id, signal);
        if (signal.aborted) return;
        setData(result);
        setError("");
        if (result.status === "queued" || result.status === "processing") {
          timer = window.setTimeout(load, 1800);
        }
      } catch (e) {
        if (!signal.aborted) setError((e as Error).message);
      }
    }
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [source.id, refresh]);

  const frame = preview.frame;
  const at = Math.round(frameTime(source, frame));
  const shot = segments.findIndex((s) => s.start <= frame && frame < s.end);
  const ranges = [{ key: "all", label: "整片", start: 0, end: source.frame_count }];
  for (const group of [...state.visibleGroups, ...state.actions]) {
    if (group.start_frame <= frame && frame < group.end_frame) {
      ranges.push({ key: group.kind, label: shotRange(group) + " 镜", start: group.start_frame, end: group.end_frame });
    }
  }
  if (shot >= 0) ranges.push({ key: "shot", label: "第 " + (shot + 1) + " 镜", ...segments[shot] });
  const range = ranges.find((r) => r.key === scope) ?? ranges[0];
  const from = Math.round(frameTime(source, range.start));
  const to = Math.round(frameTime(source, range.end));
  const all = data?.lines ?? [];
  const screen = copy || (!!data && !all.some((l) => l.origin !== "screen"));
  const rows = all.map((line, index) => ({
    line, index, start: Math.max(from, line.start_ms), end: Math.min(to, line.end_ms),
  })).filter(({ line, start, end }) => {
    if ((line.origin === "screen") !== screen || end <= start) return false;
    // Ignore a few milliseconds of the adjacent sentence, but retain short
    // phrases and shots. The whole-source transcript is never trimmed.
    return end - start >= Math.min(100, (to - from) / 5, (line.end_ms - line.start_ms) / 5);
  });
  const current = rows.find((r) => r.start <= at && at < r.end)?.index;
  useEffect(() => {
    const el = list.current;
    const row = el?.querySelector<HTMLElement>('[aria-current="true"]');
    if (el && row && (row.offsetTop < el.scrollTop || row.offsetTop + row.offsetHeight > el.scrollTop + el.clientHeight)) {
      el.scrollTop = row.offsetTop - el.clientHeight / 3;
    }
  }, [current, range.key, screen]);

  async function retry() {
    try {
      if (data?.status === "failed") setData(await clipApi.retryScript(source.id));
      setRefresh((n) => n + 1);
    } catch (e) { setError((e as Error).message); }
  }

  async function save(value: string | null) {
    if (!data || editing == null || saving) return;
    setSaving(true);
    try {
      setData(await clipApi.editLine(source.id, data, editing, value));
      setEditing(undefined);
    } catch (e) { setEditError((e as Error).message); }
    finally { setSaving(false); }
  }

  function download() {
    const cues: { start: number; end: number; text: string }[] = [];
    for (const { line, start, end } of rows) {
      const previous = cues.at(-1);
      if (previous && previous.start === start && previous.end === end) previous.text += "\r\n" + words(line);
      else cues.push({ start, end, text: words(line) });
    }
    const srt = cues.map(({ text, start, end }, i) =>
      (i + 1) + "\r\n" + srtTime(start - from) + " --> " + srtTime(end - from) + "\r\n" +
      text.replace(/\r?\n(?:\s*\r?\n)*/g, "\r\n")).join("\r\n\r\n");
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob(["\uFEFF", srt], { type: "application/x-subrip;charset=utf-8" }));
    link.download = source.original_name.replace(/\.[^.]+$/, "") + "_" + range.label + (screen ? "_画面文案" : "_口播稿") + ".srt";
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  }

  if (error || data?.status === "failed") return <div className="clip-group-message" role="alert">
    {error || data?.error}
    {(error || editable) && <button type="button" className="clip-link" onClick={retry}>重试</button>}
  </div>;
  if (!data || data.status !== "ready") return <div className="clip-group-message" role="status">
    <LoaderCircle size={15} className="animate-spin" />
    {!data ? "正在读取口播稿" : data.status === "queued" ? "口播稿已排队" :
      (data.progress < 30 ? "正在分离人声与伴奏" : data.progress < 60 ? "正在识别口播" : "正在核对画面文字")}
  </div>;

  const selected = editing == null ? null : all[editing];
  return <>
    <div className="clip-script-tools">
      <select aria-label="文稿范围" value={range.key} onChange={(event) => setScope(event.target.value)}>
        {ranges.map((r) => <option key={r.key} value={r.key}>{r.label}</option>)}
      </select>
      {all.some((l) => l.origin === "screen") && all.some((l) => l.origin !== "screen") ?
        <select aria-label="文字内容" value={screen ? "screen" : "speech"} onChange={(e) => setCopy(e.target.value === "screen")}>
          <option value="speech">口播</option><option value="screen">画面文案</option>
        </select> : <span>{screen && all.length ? "画面文案" : "口播"} · {rows.length} 句</span>}
      {data.separated && <select aria-label="试听音轨" value={sound.track} onChange={(e) => sound.select(e.target.value as AudioTrack)}>
        <option value="original">原声</option><option value="vocals">人声</option><option value="music">伴奏</option>
      </select>}
      {sound.loading && <LoaderCircle size={14} className="animate-spin" />}
      <button className="clip-icon ml-auto" type="button" disabled={!rows.length} aria-label="复制文稿" title="复制当前范围文稿"
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(rows.map((r) => words(r.line)).join("\n"));
            showToast("文稿已复制", "success");
          } catch { showToast("未能写入剪贴板", "error"); }
        }}><Copy size={15} /></button>
      <button className="clip-icon" type="button" disabled={!rows.length} aria-label="导出 SRT" title="导出当前范围 SRT" onClick={download}>
        <Download size={16} />
      </button>
    </div>
    {sound.error && <div role="status" className="clip-group-message">{sound.error}</div>}
    <div className="clip-shot-scroll" ref={list}>
      {!rows.length && <div className="clip-group-message">当前范围未识别到{screen ? "独立画面文案" : "口播"}</div>}
      {rows.map(({ line, start, end, index }) => {
        const active = at >= start && at < end;
        const playing = active && preview.playing;
        return <div className="clip-line" key={index} aria-current={active}>
          <button type="button" className="clip-line-text" title={origin[line.origin] + " · " + timecode(start) + " – " + timecode(end)}
            onClick={() => {
              const target = frameAt(source, start);
              preview.seek(Math.min(range.end - 1, Math.round(frameTime(source, target)) < start ? target + 1 : target));
            }}>
            <time>{timecode(start, false)}</time><span>{words(line)}</span>
          </button>
          <button type="button" className="clip-icon" disabled={!preview.ready || sound.loading}
            title={playing ? "暂停" : "试听此句"} aria-label={(playing ? "暂停" : "试听") + words(line)}
            onClick={() => playing ? preview.pause() : preview.play(start, end)}>
            {playing ? <Pause size={14} /> : <Play size={14} />}
          </button>
          {editable && <button type="button" className="clip-icon" title="编辑文字" aria-label={"编辑" + words(line)}
            onClick={() => {
              preview.pause();
              setDraft(words(line));
              setEditing(index);
              setEditError("");
            }}><PencilLine size={14} /></button>}
        </div>;
      })}
    </div>
    {selected && <Modal open title={screen ? "编辑画面文案" : "编辑口播"} onClose={() => !saving && setEditing(undefined)}
      subtitle={timecode(selected.start_ms) + " – " + timecode(selected.end_ms) + " · " + origin[selected.origin]}>
      <textarea className="clip-edit-line" autoFocus value={draft} aria-label="编辑文稿" maxLength={500}
        onChange={(e) => setDraft(e.target.value)} />
      <p className="text-xs text-[var(--text-muted)]">编辑仅更新这句话的文字，原声和切点保持不变。</p>
      {editError && <p role="alert" className="mt-2 text-sm">{editError}</p>}
      <div className="flex items-center gap-3 justify-end mt-4">
        {selected.edit != null && <button className="clip-link mr-auto" type="button" disabled={saving}
          onClick={() => void save(null)}>恢复原稿</button>}
        <button type="button" className="clip-button theme-btn-secondary" onClick={() => setEditing(undefined)} disabled={saving}>取消</button>
        <button type="button" className="clip-button theme-btn-primary"
          disabled={!draft.trim() || draft.trim() === words(selected) || saving}
          onClick={() => void save(draft.trim() === selected.text ? null : draft.trim())}><Check size={15} />保存</button>
      </div>
    </Modal>}
  </>;
}
