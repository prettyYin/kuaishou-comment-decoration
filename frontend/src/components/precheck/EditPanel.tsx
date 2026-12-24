import { useState } from "react";
import { Check, ChevronDown, Lightbulb, Play, Undo2 } from "lucide-react";
import { actions, type Edit, type Row, time } from "@/lib/precheck";
import { scan, suggest, type Hit, type Rule } from "@/lib/precheckRules";

export function Highlight({text, hits}: {text: string; hits: Hit[]}) {
  const pieces = [];
  let pos = 0;
  for (const hit of hits) {
    if (hit.start < pos) continue;
    pieces.push(text.slice(pos, hit.start), <mark className={hit.level === "high" ? "badge-rose" : "badge-amber"}
      key={hit.start}>{text.slice(hit.start, hit.end)}</mark>);
    pos = hit.end;
  }
  return <>{pieces}{text.slice(pos)}</>;
}

export function RowSummary({row, onClick, status}: {row: Row; onClick: () => void; status?: string}) {
  const high = row.hits.some(h => h.level === "high");
  return <button type="button" className="pc-summary" onClick={onClick}>
    <span className="pc-stamp"><Play size={11} fill="currentColor"/>{time(row.start)}</span>
    <span className="flex gap-2 items-center flex-wrap">
      <span className="text-xs theme-text-muted">{row.imported ? "导入字幕" : row.source === "voice" ? "口播" : "画面文字"}</span>
      {status ? <span className="pc-tag badge-emerald"><Check size={12} />{status}</span> :
        !!row.hits.length && <span className={"pc-tag " + (high ? "badge-rose" : "badge-amber")}>{high ? "高风险" : "中风险"}</span>}
      <span className="theme-text-muted text-xs">{[...new Set(row.hits.map(h => h.label))].join("、")}</span>
    </span>
    <span className="col-start-2 break-all font-medium text-[15px]"><Highlight text={row.text} hits={row.hits}/></span>
    <ChevronDown size={16} className="col-start-3 row-start-1 theme-text-muted" />
  </button>;
}

export function EditPanel({ row, rules, saved, duration, save, disabled }: {
  row: Row; rules: Rule[]; saved?: Edit; duration: number; save: (change?: Edit) => void; disabled: boolean;
}) {
  const [draft, setDraft] = useState<Edit>(() => saved ?? ({
    action: row.source === "voice" ? "mute" : "caption",
    start: row.start, end: row.end, text: suggest(row.text, row.hits),
    y: row.box ? +(row.box.y+row.box.height/2).toFixed(3) : .75,
    height: Math.min(.4, Math.max(.085, (row.box?.height ?? .05) + .04)), offset: 0,
  }));
  const change = (values: Partial<Edit>) => setDraft({ ...draft, ...values });
  const act = draft.action;
  const caption = act === "caption", band = caption || act === "mask";
  const hits = scan(draft.text, row.source, rules);
  const reasons = [...new Set(row.hits.map(r => r.suggestion))];
  const invalid = act !== "keep" && (draft.end > duration || draft.end - draft.start < .14999
    || draft.start < 0 || (caption && !draft.text.trim()) || (act === "voice" && !draft.recording));
  function field(label: string, key: "start" | "end" | "offset" | "y" | "height", scale = 1) {
    return <label className="text-xs theme-text-muted">{label}
      <input type="number" className="theme-input" step={scale === 1 ? .01 : .1} min={key === "height" ? 2 : 0}
        max={scale === 1 ? duration : key === "height" ? 40 : 100} value={+(draft[key]*scale).toFixed(3)}
        onChange={e => change({[key]: Number(e.target.value) / scale})}/>
    </label>;
  }
  return <div className="pc-editor space-y-3">
    {reasons.map(r => <p key={r} className="flex gap-2 text-xs leading-5 text-[var(--text-secondary)]">
      <Lightbulb size={15} className="shrink-0 mt-0.5 text-[var(--tone-amber-text)]"/>{r}</p>)}
    <div className="flex gap-3 items-center flex-wrap">
      <select aria-label="修复方式" className="theme-select" value={act}
        onChange={e => change({action: e.target.value as Edit["action"]})}>
        {Object.entries(actions).filter(([a]) => row.source === "voice"
          ? ["mute","voice","cut","keep"].includes(a) : !["mute","voice"].includes(a))
          .map(([k,v]) => <option key={k} value={k}>{v}</option>)}
      </select>
      {act !== "keep" && <span className="text-xs theme-text-muted tabular-nums">{time(draft.start)} – {time(draft.end)}</span>}
    </div>
    {(caption || act === "voice") && <>
      <label className="block text-xs theme-text-muted">{caption ? "修复后字幕" : "录音参考文案"}
        <textarea aria-label="修复文案" className="theme-input w-full mt-1.5 resize-y" rows={2} maxLength={160}
          value={draft.text} onChange={e => change({text:e.target.value})}/>
      </label>
      {!!hits.length && <p className="text-xs text-[var(--tone-amber-text)]">新文案仍命中 {[...new Set(hits.map(h => h.word))].join("、")}</p>}
    </>}
    {act === "voice" && <label className="block text-xs theme-text-muted">上传有权使用的 MP3 或 WAV。整段原声将被替换，录音超出部分会截断。
      <input className="block mt-2 w-full" type="file" accept=".mp3,.wav" onChange={e => change({recording:e.target.files?.[0]})}/>
      {draft.recording?.name}</label>}
    {act === "shot" && <div className="text-xs theme-text-muted">从原片另一处借用等长画面，保留原声。
      {field("借用起点（秒）", "offset")}</div>}
    {act === "mute" && <p className="text-xs theme-text-muted">将该时段所有声音静音，画面保持不变。</p>}
    {act === "cut" && <p className="text-xs theme-text-muted">移除这段画面和声音，后续片段会前移。</p>}
    {act !== "keep" && <details>
      <summary className="text-xs theme-text-muted cursor-pointer">{band ? "调整时间与整行遮挡范围" : "调整时间"}</summary>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 mt-2">
        {field("起点（秒）","start")}{field("终点（秒）","end")}
        {band && <>{field("中心高度 %","y",100)}{field("遮挡高度 %","height",100)}</>}
      </div>
    </details>}
    <div className="flex items-center flex-wrap justify-end gap-2">
      {saved && <button className="pc-btn mr-auto theme-text-muted" disabled={disabled} onClick={() => save()}><Undo2 size={14}/>撤销</button>}
      {act !== "keep" && <button className="pc-btn theme-btn-secondary" disabled={disabled}
        onClick={() => save({...draft, action:"keep", text: row.text})}>保留原句</button>}
      <button disabled={disabled || invalid} onClick={() => save(act === "keep" ? {...draft, text: row.text} : draft)} className="pc-btn theme-btn-primary">
        <Check size={15}/>{act === "keep" ? "确认保留" : "确认修改"}
      </button>
    </div>
  </div>;
}
