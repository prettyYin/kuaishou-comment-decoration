import { useEffect, useState } from "react";
import { ArrowLeft, ChevronRight, Download, Film, Layers, LoaderCircle, Play } from "lucide-react";
import { Modal } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { clipApi } from "@/lib/clipLab";
import { library, type Asset, type AssetDetail, type Candidates, type Related } from "@/lib/clipLibrary";
import { indexScript } from "./shotScript";

export function duration(item: Asset) {
  const sec = item.duration_ms / 1000;
  return sec < 60 ? sec.toFixed(2) + " 秒" : Math.floor(sec / 60) + ":" + (sec % 60).toFixed(2).padStart(5, "0");
}

export function shotLabel(item: Pick<Asset, "first_shot" | "last_shot">) {
  return "第 " + item.first_shot + (item.first_shot === item.last_shot ? "" : "～" + item.last_shot) + " 镜";
}

export function DownloadAsset({ item, compact = false }: { item: Asset; compact?: boolean }) {
  const { can } = useAuth();
  const { showToast } = useToast();
  const [pending, setPending] = useState(false);
  if (!can(PERMS.CLIP_LAB_EXPORT)) return null;
  if (item.kind === "fragment") return <span className="text-xs theme-text-muted">残片仅供核对</span>;
  async function save() {
    setPending(true);
    try { await library.download(item); }
    catch (e) { showToast(e instanceof Error ? e.message : "导出失败", "error"); }
    finally { setPending(false); }
  }
  return <button type="button" disabled={pending} onClick={save} title={"导出 " + item.display_name}
    aria-label={"导出 " + item.display_name}
    className={"inline-flex items-center justify-center gap-1.5 shrink-0 rounded-xl h-9 text-sm disabled:opacity-50 " +
      (compact ? "theme-btn-secondary w-9" : "theme-btn-primary px-4")}>
    {pending ? <LoaderCircle size={15} className="animate-spin" /> : <Download size={15} />}
    {!compact && (pending ? "导出中" : "导出 MP4")}
  </button>;
}

export function AssetMedia({ item, player = false }: { item: Asset; player?: boolean }) {
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let src = "";
    setUrl("");
    setError("");
    library.media(item, player ? "preview" : "cover", controller.signal).then(file => {
      if (!controller.signal.aborted) {
        src = URL.createObjectURL(file);
        setUrl(src);
      }
    }).catch(e => { if (!controller.signal.aborted) setError(e.message || "加载媒体失败"); });
    return () => { controller.abort(); if (src) URL.revokeObjectURL(src); };
  }, [item.id, item.segment, player, retry]);
  if (player) {
    if (error) return <button className="text-sm text-white/80 px-6" onClick={() => setRetry(n => n + 1)}>
      {error} · 重新加载</button>;
    return url ? <video className="h-full w-full object-contain" controls autoPlay playsInline src={url}
      onError={() => setError("无法播放该片段")} /> :
      <div className="flex items-center gap-2 text-white/75 text-sm"><LoaderCircle size={16} className="animate-spin" />正在载入原速预览</div>;
  }
  return url ? <>
    <img alt="" className="absolute inset-0 w-full h-full object-cover blur-xl opacity-50 scale-125" src={url} />
    <img alt="" className="absolute inset-0 w-full h-full object-contain" src={url} />
  </> : <Film className="text-white/50" aria-hidden />;
}

function AssetRow({ item, select, matched }: { item: Asset; select: (a: Asset) => void; matched?: boolean }) {
  return <div className="flex gap-2 items-center py-2.5 border-b border-[var(--border-subtle)] last:border-0">
    <button className="text-left flex items-center min-w-0 gap-2 flex-1 hover:text-[var(--accent-1)]"
      onClick={() => select(item)}>
      <span className="rounded-lg bg-[var(--surface-hover)] size-8 grid place-items-center shrink-0">
        {item.has_children ? <Layers size={16} /> : <Play size={14} />}
      </span>
      <span className="flex-1 min-w-0">
        <span className="block text-sm font-medium break-all">
          {matched && <span className="badge-emerald rounded px-1.5 py-0.5 mr-1.5 text-xs">匹配</span>}
          {item.display_name}
        </span>
        <span className="block text-xs theme-text-muted truncate mt-1">{shotLabel(item)} · {duration(item)} · {item.original_name}</span>
      </span>
      <ChevronRight className="shrink-0" size={16} />
    </button>
    <DownloadAsset item={item} compact />
  </div>;
}

function Relatives({ item, select }: { item: Asset; select: (a: Asset) => void }) {
  const [keep, setKeep] = useState(true);
  const [data, setData] = useState<Related>();
  const [error, setError] = useState("");
  useEffect(() => {
    const ctrl = new AbortController();
    setData(undefined);
    setError("");
    library.related(item.id, keep, ctrl.signal).then(res => {
      if (!ctrl.signal.aborted) setData(res);
    }).catch(e => { if (!ctrl.signal.aborted) setError(e.message); });
    return () => ctrl.abort();
  }, [item.id, keep]);
  return <section className="space-y-3 mt-5">
    <div className="flex gap-2 justify-between flex-wrap items-center">
      <h3 className="font-semibold text-sm">同类素材</h3>
      <label className="flex gap-2 text-xs items-center"><input type="checkbox" checked={keep}
        onChange={e => setKeep(e.target.checked)} />避开本片已用画面</label>
    </div>
    {error && <p className="text-xs theme-text-muted">{error}</p>}
    {data && <>
      {!data.alternatives.length && <p className="text-xs theme-text-muted">暂无符合条件的已确认不同源素材</p>}
      {data.alternatives.map(([first, ...others]) => <div key={first.id}>
        <AssetRow item={first} select={select} />
        {others.length > 0 && <details className="pl-4">
          <summary className="text-xs cursor-pointer theme-text-accent">其他剪法 · {others.length}</summary>
          {others.map(a => <AssetRow item={a} key={a.id} select={select} />)}
        </details>}
      </div>)}
      <h3 className="font-semibold text-sm">同源素材</h3>
      {!data.same_origin.length && <p className="text-xs theme-text-muted">暂无已确认的同源剪法</p>}
      {data.same_origin.map(a => <AssetRow key={a.id} item={a} select={select} />)}
    </>}
  </section>;
}

function Alternatives({ item, select }: { item: Asset; select: (a: Asset) => void }) {
  const [keep, setKeep] = useState(true);
  const [local, setLocal] = useState(item.continuous);
  const [input, setInput] = useState("");
  const [required, setRequired] = useState("");
  const [data, setData] = useState<Candidates>();
  const [error, setError] = useState("");
  useEffect(() => {
    const ctrl = new AbortController();
    setData(undefined);
    setError("");
    library.candidates(item, keep, local, required, ctrl.signal).then(res => {
      if (!ctrl.signal.aborted) setData(res);
    }).catch(e => { if (!ctrl.signal.aborted) setError(e.message); });
    return () => ctrl.abort();
  }, [item, keep, local, required]);
  return <section className="space-y-3 mt-5">
    <div className="flex gap-2 justify-between flex-wrap items-center">
      <h3 className="font-semibold text-sm">替换候选{data && " · " + data.items.length}</h3>
      <label className="flex gap-2 text-xs items-center"><input type="checkbox" checked={keep}
        onChange={e => setKeep(e.target.checked)} />避开本片已用画面</label>
    </div>
    {item.continuous && <label className="flex gap-2 text-xs items-center"><input type="checkbox"
      checked={local} onChange={e => setLocal(e.target.checked)} />组内局部替换，保持相邻画面连贯</label>}
    <form className="flex gap-2" onSubmit={e => { e.preventDefault(); setRequired(input.trim()); }}>
      <input aria-label="额外口播要求" type="search" className="theme-input flex-1 min-w-0 text-sm h-9 rounded-lg px-2"
        placeholder="口播明确要求，如 眼下 刷头" maxLength={160}
        value={input} onChange={e => { setInput(e.target.value); if (!e.target.value) setRequired(""); }} />
      <button className="theme-btn-secondary px-3 rounded-lg text-sm">筛选</button>
    </form>
    <p className="theme-text-muted text-xs">按原速覆盖 {duration(item)}，不限镜头数
      {data && data.requires.length > 0 && " · 须有" + data.requires.join("、")}</p>
    {error && <p className="text-sm theme-text-muted">{error}</p>}
    {!data && !error && <p className="text-sm theme-text-muted">正在匹配素材…</p>}
    {data?.reason && <p className="text-sm theme-text-muted">保留原镜 · {data.reason}</p>}
    {data?.items.map(a => <AssetRow key={a.id + "/" + a.segment} item={a} select={select} />)}
  </section>;
}

function PlayerContent({ item, select, search }: { item: Asset; select: (a: Asset) => void; search: string }) {
  const [detail, setDetail] = useState<AssetDetail>();
  const [error, setError] = useState("");
  const [script, setScript] = useState("");
  useEffect(() => {
    const ctrl = new AbortController();
    library.detail(item, search, ctrl.signal).then(data => {
      if (ctrl.signal.aborted) return;
      setDetail(data);
      clipApi.script(item.source_id, ctrl.signal).then(result => {
        if (ctrl.signal.aborted || result.status !== "ready") return;
        const lines = indexScript(result.lines, data.boundaries_ms)(1, data.boundaries_ms.length - 1);
        setScript(lines.map(({ line }) => line.edit ?? line.text).join(" "));
      }).catch(() => { /* Silent sources and disabled transcription have no dialogue. */ });
    }).catch(e => { if (!ctrl.signal.aborted) setError(e.message); });
    return () => ctrl.abort();
  }, [item, search]);
  return <div className="grid gap-5 md:grid-cols-[minmax(240px,0.85fr)_minmax(300px,1fr)]">
    <div className="rounded-2xl bg-black h-[42vh] md:h-[62vh] flex justify-center items-center overflow-hidden">
      <AssetMedia item={item} player />
    </div>
    <div className="min-w-0 md:max-h-[62vh] md:overflow-y-auto md:pr-2">
      <div className="flex flex-wrap gap-3 justify-between items-center">
        <div className="text-sm font-semibold">{shotLabel(item)} · {duration(item)}</div>
        <DownloadAsset item={item} />
      </div>
      <p className="mt-3 text-xs theme-text-muted break-all">{item.original_name}</p>
      <div className="flex flex-wrap gap-2 text-xs mt-3">
        <span className="badge-slate px-2 py-1 rounded-lg">{item.original ? "保留原字幕" : "已去字幕"}</span>
        {item.groups.map(group => <span key={group} className="badge-slate px-2 py-1 rounded-lg">{group}</span>)}
        <span className="theme-text-muted py-1">裂变引用 {item.usage_count} 次</span>
      </div>
      {detail && detail.actions.length > 0 && <p className="text-xs theme-text-muted mt-3">
        镜内动作 · {detail.actions.join(" → ")}</p>}
      {script && <section className="mt-4 rounded-xl p-3 bg-[var(--surface-hover)]">
        <h3 className="font-medium text-xs theme-text-muted mb-1">口播稿</h3>
        <p className="text-sm leading-relaxed whitespace-pre-line">{script}</p>
      </section>}
      {error && <p className="text-sm theme-text-muted mt-4">{error}</p>}
      {detail?.parent && <button className="flex items-center text-left break-all text-sm theme-text-accent gap-1 mt-5"
        onClick={() => select(detail.parent!)}><ArrowLeft className="shrink-0" size={15} />
        {item.segment == null ? "查看所属组合" : "查看完整单镜"} · {detail.parent.display_name}</button>}
      {detail && detail.segments.length > 0 && <section className="mt-5">
        <h3 className="text-sm font-semibold">可独立使用的动作 · {detail.segments.length}</h3>
        {detail.segments.map(part => <AssetRow key={part.segment} item={part} select={select} />)}
      </section>}
      {detail && detail.children.length > 0 && <section className="mt-5">
        <h3 className="text-sm font-semibold">组合内容 · {detail.children.length}</h3>
        {detail.children.map(child => <AssetRow key={child.id} item={child} select={select}
          matched={detail.matched_children.includes(child.id)} />)}
      </section>}
      {item.portrait && <Relatives item={item} select={select} />}
      {item.has_profile && !item.portrait && <Alternatives item={item} select={select} />}
    </div>
  </div>;
}

export function LibraryPlayer({ initial, search, close }: { initial: Asset; search: string; close: () => void }) {
  const [history, setHistory] = useState([initial]);
  const item = history[history.length - 1];
  return <Modal open onClose={close} title={item.display_name} subtitle={[item.category, item.subtype, item.person].filter(Boolean).join(" · ")}
    maxWidthClass="max-w-4xl">
    {history.length > 1 && <button className="theme-text-accent inline-flex gap-1 items-center text-sm mb-3"
      onClick={() => setHistory(h => h.slice(0, -1))}><ArrowLeft size={15} />返回上一条</button>}
    <PlayerContent key={item.id + "/" + item.segment} item={item} search={search} select={next => setHistory(h => [...h, next])} />
  </Modal>;
}
