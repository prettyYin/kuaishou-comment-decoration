import { useEffect, useState } from "react";
import { ArrowLeftRight, Download, Library, LoaderCircle } from "lucide-react";
import { Modal } from "@/components/Modal";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { clipApi, type ClipDetail, type OriginalItem } from "@/lib/clipLab";
import { groupName, shotRange, typeTint } from "./RecommendationList";
import type { Preview } from "./usePreview";

const title = (s: OriginalItem) => s.kind === "kol" ? groupName : "一镜到底";
const number = (s: OriginalItem) => s.first_shot === s.last_shot ? String(s.first_shot) : shotRange(s);
const seconds = (ms: number) => (ms / 1000).toFixed(2) + " 秒";
const key = (s: OriginalItem) => [s.source_id, s.version, s.start_frame, s.end_frame].join("-");
const name = (s: OriginalItem) => s.original_name.replace(/\.[^.]+$/, "");

export function OriginalLibrary({ source, preview, blocked }: {
  source: ClipDetail; preview: Preview; blocked: boolean;
}) {
  const { can } = useAuth();
  const [open, setOpen] = useState(false);
  if (!can(PERMS.CLIP_LAB_EXPORT)) return null;
  return <>
    <button type="button" className="clip-link" disabled={blocked} aria-haspopup="dialog"
      title={blocked ? "请先保存切点" : "查看、下载或整段替换"} onClick={() => { preview.pause(); setOpen(true); }}>
      <Library size={14} />整段素材
    </button>
    {open && <LibraryDialog source={source} frame={preview.frame} onClose={() => setOpen(false)} />}
  </>;
}

function LibraryDialog({ source, frame, onClose }: { source: ClipDetail; frame: number; onClose: () => void }) {
  const [items, setItems] = useState<OriginalItem[]>();
  const [targetKey, setTarget] = useState("");
  const [candidateKey, setCandidate] = useState("");
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const mine = items?.filter(s => s.source_id === source.id && s.version === source.version) ?? [];
  const target = mine.find(s => key(s) === targetKey) ??
    mine.find(s => s.start_frame <= frame && frame < s.end_frame) ?? mine[0];
  const choices = items?.filter(s => s.source_id !== source.id && s.kind === target?.kind && s.ready) ?? [];
  const candidate = choices.find(s => key(s) === candidateKey);
  const selected = candidate ?? target;

  useEffect(() => {
    const controller = new AbortController();
    setError("");
    clipApi.originals(source.id, controller.signal).then(setItems).catch(e => {
      if (!controller.signal.aborted) setError(e.message || "读取整段素材失败");
    });
    return () => controller.abort();
  }, [source.id, attempt]);

  useEffect(() => {
    if (!selected?.ready) return;
    const controller = new AbortController();
    let video = "";
    setError("");
    clipApi.original(selected, controller.signal).then(blob => {
      if (!controller.signal.aborted) {
        video = URL.createObjectURL(blob);
        setUrl(video);
      }
    }).catch(e => {
      if (!controller.signal.aborted) setError(e.message || "读取原片段失败");
    });
    return () => {
      controller.abort();
      if (video) URL.revokeObjectURL(video);
      setUrl("");
    };
  }, [selected]);

  async function replace() {
    if (!target || !candidate || busy) return;
    setBusy(true);
    setError("");
    try {
      const file = await clipApi.replaceOriginal(target, candidate);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(file);
      link.download = name(target) + "_替换" + number(target) + "_" + name(candidate) + "_" + number(candidate) + ".mp4";
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    } catch (e) {
      setError(e instanceof Error ? e.message : "导出失败");
    } finally {
      setBusy(false);
    }
  }

  return <Modal open onClose={onClose} title="整段素材" subtitle="原字幕和原声随画面一起保留，替换后按素材实际时长导出新成片。" maxWidthClass="max-w-3xl">
    {error && <p role="alert" className="text-rose-500 text-sm mb-2">{error}
      <button type="button" className="ml-2 underline" onClick={() => setAttempt(n => n+1)}>重试</button></p>}
    {!items && !error && <LoaderCircle className="animate-spin" />}
    {items && !target && <p className="text-sm">当前切点版本暂无整段素材，请刷新后查看。</p>}
    {target && selected && <div className="clip-review clip-originals">
      <div className="clip-original-video">
        {url ? <video src={url} controls playsInline aria-label="原片段预览" />
          : selected.ready ? !error && <LoaderCircle className="animate-spin" />
          : <button type="button" className="clip-link" onClick={() => setAttempt(n => n+1)}>原片段尚未就绪 · 刷新</button>}
      </div>
      <div className="min-w-0 flex flex-col gap-3">
        <strong>本片素材</strong>
        <div className="flex flex-col gap-1.5">
          {mine.map(item => <button key={key(item)} type="button" className="clip-original-row" style={typeTint[item.kind]}
            disabled={busy} aria-pressed={target === item} onClick={() => { setTarget(key(item)); setCandidate(""); }}>
            <span className="tabular-nums">{number(item)}</span>
            <span className="clip-badge clip-group-tag">{title(item)}</span>
            <span className="ml-auto text-xs tabular-nums">{seconds(item.duration_ms)}</span>
          </button>)}
        </div>
        <label className="mt-1 flex flex-col gap-2">
          <strong>整段替换</strong>
          <select aria-label="替换素材" className="w-full rounded-lg p-2 border border-[var(--border-subtle)] bg-[var(--bg-secondary)]"
            value={candidateKey} disabled={busy || !choices.length || !target.ready}
            onChange={e => setCandidate(e.target.value)}>
            <option value="">{choices.length ? "保留本片素材" : "其他成片暂无同类型素材"}</option>
            {choices.map(item => <option key={key(item)} value={key(item)}>
              {number(item)} · {seconds(item.duration_ms)} · {name(item)}
            </option>)}
          </select>
        </label>
        <div className="text-xs leading-5 theme-text-muted break-all">
          {selected.original_name} · {number(selected)} · {seconds(selected.duration_ms)}
          {candidate && <p>替换后成片时长约 {seconds(source.duration_ms - target.duration_ms + candidate.duration_ms)}</p>}
        </div>
        <div className="mt-auto flex flex-wrap gap-3 items-center">
          {url && <a href={url} download={name(selected) + "_" + title(selected) + "_" + number(selected) + ".mp4"}
            className="clip-link"><Download size={14} />下载原片段</a>}
          {candidate && <button type="button" className="clip-button theme-btn-primary" disabled={busy} onClick={() => void replace()}>
            {busy ? <LoaderCircle className="animate-spin" size={14} /> : <ArrowLeftRight size={14} />}
            {busy ? "正在导出…" : "导出替换成片"}
          </button>}
        </div>
      </div>
    </div>}
  </Modal>;
}
