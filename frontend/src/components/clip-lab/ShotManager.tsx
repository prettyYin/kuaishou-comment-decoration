import { useEffect, useState, type ReactNode } from "react";
import { ChevronDown, ChevronRight, LockKeyhole, LockKeyholeOpen, Play } from "lucide-react";
import { clock } from "./RemixPlayer";
import { seconds, type ShotNode, type Snapshot } from "@/lib/clipStudio";
import type { Plan, Position } from "@/lib/clipRemix";

interface Props {
  data: Snapshot;
  plan: Plan;
  result: boolean;
  busy: boolean;
  focus?: Position;
  pin: (key?: string, remove?: boolean) => void;
  toggle: (frame: number | string) => void;
  jump: (row: Position, play: boolean) => void;
}

const filters = ["全部", "已固定", "可替换", "保留"];
const icon = "rounded-lg w-7 h-8 grid place-items-center hover:bg-[var(--surface-hover)] shrink-0";

function flatten(tree: ShotNode[]): ShotNode[] {
  return tree.flatMap(node => [node, ...flatten(node.children)]);
}

export function ShotManager({ data, plan, busy, result, focus, pin, toggle, jump }: Props) {
  const [filter, setFilter] = useState(0);
  const [opened, setOpened] = useState<string[]>([]);
  const all = flatten(data.tree);
  const groups = all.filter(n => n.children.length);
  const pins = data.pins.map(p => p.key);
  useEffect(() => {
    if (!focus) return;
    setFilter(0);
    const parents = groups.filter(n => focus.start_ms >= n.start_ms && focus.start_ms < n.end_ms);
    setOpened(old => Array.from(new Set([...old, ...parents.map(n => n.key)])));
    const timer = window.setTimeout(() => document.getElementById("shot-" + focus.start_frame + "-" + focus.end_frame)
      ?.scrollIntoView({ block: "nearest" }), 50);
    return () => clearTimeout(timer);
  }, [focus]);

  function display(n: ShotNode, depth = 0, inherited = false): ReactNode {
    const direct = pins.includes(n.key);
    const locked = direct || inherited;
    const rows = plan.positions.filter(r => r.start_ms < n.end_ms-.01 && r.end_ms > n.start_ms+.01);
    const row = rows[0];
    const own = row && n.key === row.start_frame+"-"+row.end_frame;
    const available = n.slot ? data.siblings.includes(n.slot) : own && data.choices.includes(row.start_frame);
    const selected = rows.filter(r => r.replacement);
    const children = n.children.map(c => display(c, depth+1, locked)).filter(Boolean);
    const visible = !filter || (filter === 1 ? locked : filter === 2 ? available : !selected.length);
    if (!row || (!visible && !children.length)) return null;
    const expand = opened.includes(n.key) || !!filter;
    const label = (n.key.includes("/") ? "素材 " : "") + "第 " + n.first + (n.last && n.last !== n.first ? "～"+n.last : "") + " 镜";
    const change = n.slot ? row.replacement?.edits?.[n.slot.split("/")[1]] : own ? row.replacement : null;
    const hint = inherited ? "由上级固定，先解除父组" : direct ? "解除固定" : result ? "固定当前成片画面" : "固定原片画面";
    const locate = (play: boolean, padding = 0) => jump({ ...row, start_ms: Math.max(0, n.start_ms-padding),
      end_ms: Math.min(plan.positions.at(-1)!.end_ms, n.end_ms+padding) }, play);
    return <div key={n.key} id={"shot-" + n.key}>
      <div className={"flex items-start gap-1 pr-3 py-3 border-b border-[var(--border-subtle)] " +
        (locked ? "bg-amber-500/10" : focus?.start_frame === row.start_frame && own ? "bg-[var(--surface-hover)]" : "")}
        style={{ paddingLeft: 8+depth*14 }}>
        {n.children.length > 0 ? <button className={icon} aria-label={(expand ? "收起" : "展开")+label}
          onClick={() => { setFilter(0); setOpened(old => expand ? old.filter(k => k !== n.key) : [...old, n.key]); }}>
          {expand ? <ChevronDown size={15} /> : <ChevronRight size={15} />}</button> : <span className="w-2" />}
        {available && !result && <input type="checkbox" className="mt-2.5 accent-[var(--accent-1)] mr-1.5"
          aria-label={"替换"+label} checked={!!change} disabled={busy} onChange={() => toggle(n.slot || row.start_frame)} />}
        <button className="min-w-0 flex-1 text-left" onClick={() => locate(false)}>
          <span className="flex items-center gap-2 text-xs theme-text-muted flex-wrap">
            <span>{label}</span><span className="tabular-nums">{clock(n.start_ms)} · {seconds((n.end_ms-n.start_ms)/1000)}</span>
            {!!selected.length && <span className="theme-text-accent">{own || n.key.includes("/") ? "替换" : selected.length+" 处替换"}</span>}
          </span>
          <span className="block text-sm font-medium mt-1 break-all">{n.name}</span>
            {n.speech && !(expand && children.length) && <span className="block text-sm leading-relaxed mt-1 whitespace-pre-wrap break-words"
              aria-label="原片口播稿">{n.speech}</span>}
          {change ? <span className="text-xs mt-1 block theme-text-accent break-all">
            → {change.original_name} · 第 {change.first_shot}{change.last_shot !== change.first_shot && "～"+change.last_shot} 镜 · {change.speed.toFixed(2)}×
          </span> : own && <span className="block text-xs mt-1 theme-text-muted">{row.reason}</span>}
        </button>
        {change && <button className="text-xs theme-text-accent px-1 h-8 shrink-0" title="连同前后各 0.6 秒播放"
          onClick={() => locate(true,600)}>看衔接</button>}
        <button className={icon} onClick={() => locate(true)} title={"播放"+label}><Play size={14} /></button>
        <button className={icon + (inherited ? " opacity-40" : direct ? " text-amber-500" : " theme-text-muted")}
          title={hint} aria-label={hint+label} disabled={inherited || busy} onClick={() => pin(n.key, direct)}>
          {locked ? <LockKeyhole size={16} /> : <LockKeyholeOpen size={16} />}
        </button>
      </div>
      {expand && children}
    </div>;
  }

  const tree = data.tree.map(n => display(n)).filter(Boolean);
  return <section className="glass-panel rounded-2xl overflow-hidden flex flex-col min-w-0">
    <header className="px-4 py-3 flex gap-3 items-center text-xs">
      <h2 className="text-sm font-semibold mr-auto">镜头管理</h2>
      <button className="theme-text-accent" onClick={() => { setFilter(0); setOpened(opened.length || filter ? [] : groups.map(n => n.key)); }}>
        {opened.length || filter ? "全部收起" : "全部展开"}</button>
      <button className="theme-text-muted disabled:opacity-40" title="一键解绑全部固定"
        disabled={!pins.length || busy} onClick={() => pin(undefined, true)}>全部解绑</button>
    </header>
    <div className="px-4 flex gap-1 pb-3 border-b border-[var(--border-subtle)]">
      {filters.map((name, i) => <button key={name} className={"px-3 h-7 rounded-lg text-xs " +
        (filter === i ? "badge-crimson font-medium" : "theme-text-muted hover:bg-[var(--surface-hover)]")}
        onClick={() => setFilter(i)}>{name}</button>)}
    </div>
    <div className="overflow-auto flex-1 max-h-[min(64vh,675px)]">
      {tree.length ? tree : <p className="p-6 text-sm theme-text-muted">暂无{filters[filter]}镜头</p>}
    </div>
  </section>;
}
