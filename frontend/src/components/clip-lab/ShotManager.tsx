import { useEffect, useState, type ReactNode } from "react";
import { ChevronDown, ChevronRight, LockKeyhole, LockKeyholeOpen, Pause, Play } from "lucide-react";
import { clock } from "./RemixPlayer";
import { sectionNames, typeTint } from "./RecommendationList";
import { seconds, type ShotNode, type Snapshot } from "@/lib/clipStudio";
import type { Plan, Position } from "@/lib/clipRemix";

interface Props {
  data: Snapshot;
  plan: Plan;
  result: boolean;
  busy: boolean;
  focus?: Position;
  pin: (key?: string, remove?: boolean) => void;
  playingKey?: string;
  readOnly?: boolean;
  jump: (row: Position, play?: string) => void;
}

const icon = "rounded-lg w-7 h-8 grid place-items-center hover:bg-[var(--surface-hover)] shrink-0";

function flatten(tree: ShotNode[]): ShotNode[] {
  return tree.flatMap(node => [node, ...flatten(node.children)]);
}

export function ShotManager({ data, plan, busy, result, focus, pin, jump, playingKey, readOnly }: Props) {
  const [opened, setOpened] = useState<string[]>([]);
  const all = flatten(data.tree);
  const groups = all.filter(n => n.children.length);
  const pins = data.pins.map(p => p.key);
  useEffect(() => {
    if (!focus) return;
    const parents = groups.filter(n => focus.start_ms >= n.start_ms && focus.start_ms < n.end_ms);
    setOpened(old => Array.from(new Set([...old, ...parents.map(n => n.key)])));
    const timer = window.setTimeout(() => document.getElementById("shot-" + focus.start_frame + "-" + focus.end_frame)
      ?.scrollIntoView({ block: "nearest" }), 50);
    return () => clearTimeout(timer);
  }, [focus]);

  function display(n: ShotNode, depth = 0, inherited = false): ReactNode {
    const direct = !readOnly && pins.includes(n.key);
    const locked = direct || inherited;
    const row = plan.positions.find(r => r.start_ms < n.end_ms-.01 && r.end_ms > n.start_ms+.01);
    if (!row) return null;
    const own = n.key === row.start_frame+"-"+row.end_frame;
    const playing = playingKey === n.key;
    const change = n.slot ? row?.replacement?.edits?.[n.slot.split("/")[1]] : own ? row.replacement : null;
    const expand = opened.includes(n.key);
    const children = expand ? n.children.map(c => display(c, depth+1, locked)).filter(Boolean) : [];
    const label = (n.key.includes("/") ? "素材 " : "") + "第 " + n.first + (n.last && n.last !== n.first ? "～"+n.last : "") + " 镜";
    const hint = inherited ? "由上级固定，先解除父组" : direct ? "解除固定" : result ? "固定当前成片画面" : "固定原片画面";
    const locate = (play: boolean) => jump({ ...row, start_ms: n.start_ms, end_ms: n.end_ms }, play ? n.key : undefined);
    return <div key={n.key} id={"shot-" + n.key}>
      <div className={"flex items-start gap-1 pr-3 py-3 border-b border-[var(--border-subtle)] " +
        (locked ? "bg-amber-500/10" : focus?.start_frame === row.start_frame && own ? "bg-[var(--surface-hover)]" : "")}
        style={{ paddingLeft: 8+depth*14 }}>
        {n.children.length > 0 ? <button className={icon} aria-label={(expand ? "收起" : "展开")+label}
          onClick={() => { setOpened(old => expand ? old.filter(k => k !== n.key) : [...old, n.key]); }}>
          {expand ? <ChevronDown size={15} /> : <ChevronRight size={15} />}</button> : <span className="w-2" />}
        <button className="min-w-0 flex-1 text-left" onClick={() => locate(false)}>
          <span className="flex items-center gap-2 text-xs theme-text-muted flex-wrap">
            <span>{label}</span><span className="tabular-nums">{clock(n.start_ms)} · {seconds((result && own && change?.whole ? change.duration_ms : n.end_ms-n.start_ms)/1000)}</span>
            {n.section && <span className="clip-badge clip-group-tag whitespace-nowrap" style={typeTint[n.section]}>
              {sectionNames[n.section]}
            </span>}
          </span>
            {n.speech && !(expand && children.length) && <span className="block text-sm leading-relaxed mt-1 whitespace-pre-wrap break-words"
              aria-label="原片口播稿">{n.speech}</span>}
          {change?.whole ? <span className="text-xs mt-1 block theme-text-muted break-all">
            {change.original_name} · 整段原声 · {seconds(change.duration_ms/1000)}
          </span> : change ? <span className="text-xs mt-1 block theme-text-accent break-all">
            → {change.original_name} · 第 {change.first_shot}{change.last_shot !== change.first_shot && "～"+change.last_shot} 镜 · {change.speed.toFixed(2)}×
          </span> : null}
        </button>
        <button className={icon + (playing ? " theme-btn-primary" : "")} onClick={() => locate(true)}
          aria-pressed={playing} aria-label={(playing ? "暂停" : "播放")+label} title={(playing ? "暂停" : "播放")+label}>
          {playing ? <Pause size={15} fill="currentColor" /> : <Play size={15} />}
        </button>
        {!readOnly && <button className={icon + (inherited ? " opacity-40" : direct ? " text-amber-500" : " theme-text-muted")}
          title={hint} aria-label={hint+label} disabled={inherited || busy} onClick={() => pin(n.key, direct)}>
          {locked ? <LockKeyhole size={16} /> : <LockKeyholeOpen size={16} />}
        </button>}
      </div>
      {expand && children}
    </div>;
  }

  const tree = data.tree.map(n => display(n)).filter(Boolean);
  return <section className="glass-panel rounded-2xl overflow-hidden flex flex-col min-w-0">
    <header className="px-4 py-3 flex gap-3 items-center text-xs">
      <h2 className="text-sm font-semibold mr-auto">镜头管理</h2>
      <button className="theme-text-accent" onClick={() => { setOpened(opened.length ? [] : groups.map(n => n.key)); }}>
        {opened.length ? "全部收起" : "全部展开"}</button>
      {!readOnly && <button className="theme-text-muted disabled:opacity-40" title="一键解绑全部固定"
        disabled={!pins.length || busy} onClick={() => pin(undefined, true)}>全部解绑</button>}
    </header>
    <div className="overflow-auto flex-1 max-h-[min(64vh,675px)]">
      {tree.length ? tree : <p className="p-6 text-sm theme-text-muted">暂无镜头</p>}
    </div>
  </section>;
}
