import { createContext, useContext, useEffect, useRef, useState } from "react";
import { ArrowLeft, ChevronRight, Download, Film, Layers, LoaderCircle, Play, X } from "lucide-react";
import { Modal } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { library, type Asset, type AssetDetail, type Candidates, type Related } from "@/lib/clipLibrary";

const SetPreviewOpen = createContext<(open: boolean) => void>(() => {});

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

function useAssetMedia(item: Asset, part: "preview" | "cover", enabled = true) {
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    setUrl("");
    setError("");
    if (!enabled) return;
    const controller = new AbortController();
    let src = "";
    library.media(item, part, controller.signal).then(file => {
      if (!controller.signal.aborted) {
        src = URL.createObjectURL(file);
        setUrl(src);
      }
    }).catch(e => { if (!controller.signal.aborted) setError(e.message || "加载媒体失败"); });
    return () => { controller.abort(); if (src) URL.revokeObjectURL(src); };
  }, [item.id, item.segment, item.original, part, enabled, retry]);
  return { url, error, retry: () => setRetry(n => n + 1), fail: () => setError("无法播放该片段") };
}

export function AssetMedia({ item, player = false, suspended = false }: {
  item: Asset; player?: boolean; suspended?: boolean;
}) {
  const { url, error, retry, fail } = useAssetMedia(item, player ? "preview" : "cover");
  const video = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    const el = video.current;
    if (!suspended || !el || el.paused) return;
    el.pause();
    return () => { if (el.isConnected) void el.play().catch(() => {}); };
  }, [suspended]);
  if (player) {
    if (error) return <button className="text-sm text-white/80 px-6" onClick={retry}>
      {error} · 重新加载</button>;
    return url ? <video ref={video} className="h-full w-full object-contain" controls autoPlay={!suspended} playsInline src={url}
      onError={fail} /> :
      <div className="flex items-center gap-2 text-white/75 text-sm"><LoaderCircle size={16} className="animate-spin" />正在载入原速预览</div>;
  }
  return url ? <>
    <img alt="" className="absolute inset-0 w-full h-full object-cover blur-xl opacity-50 scale-125" src={url} />
    <img alt="" className="absolute inset-0 w-full h-full object-contain" src={url} />
  </> : <Film className="text-white/50" aria-hidden />;
}

function Thumbnail({ item }: { item: Asset }) {
  const button = useRef<HTMLButtonElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const setPreviewOpen = useContext(SetPreviewOpen);
  const [visible, setVisible] = useState(false);
  const [mode, setMode] = useState<"idle" | "waiting" | "hover" | "open">("idle");
  const cover = useAssetMedia(item, "cover", visible);
  const preview = useAssetMedia(item, "preview", mode === "hover" || mode === "open");
  useEffect(() => {
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) {
        setVisible(true);
        observer.disconnect();
      }
    }, { rootMargin: "120px" });
    observer.observe(button.current!);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    if (mode === "waiting") {
      const timer = window.setTimeout(() => setMode("hover"), 160);
      return () => window.clearTimeout(timer);
    }
    if (mode === "open") {
      const box = dialog.current!;
      setPreviewOpen(true);
      box.showModal();
      return () => { box.close(); setPreviewOpen(false); };
    }
  }, [mode, setPreviewOpen]);

  const label = "预览" + (item.has_children ? "组合" : "片段") + " · " + item.display_name;
  const close = () => setMode("idle");
  return <>
    <button type="button" ref={button} aria-label={label} aria-haspopup="dialog"
      onPointerMove={e => { if (e.pointerType === "mouse" && mode === "idle") setMode("waiting"); }}
      onPointerLeave={() => setMode(current => current === "open" ? current : "idle")}
      onClick={() => setMode("open")}
      className={"relative grid place-items-center shrink-0 w-11 mr-3 aspect-[9/16] rounded-lg bg-black overflow-hidden " +
        "origin-left transition-transform duration-200 motion-reduce:transition-none focus-visible:outline-2 focus-visible:outline-[var(--accent-1)] " +
        (mode === "hover" ? "z-10 scale-[1.4] shadow-xl ring-1 ring-[var(--accent-1)]" : "")}>
      {cover.url ? <img alt="" src={cover.url} className="absolute inset-0 size-full object-contain" />
        : <Film className="text-white/50" size={18} />}
      {mode === "hover" && preview.url && !preview.error &&
        <video muted autoPlay loop playsInline src={preview.url} poster={cover.url || undefined}
          className="absolute inset-0 size-full object-contain" onError={preview.fail} />}
      {mode === "hover" && !preview.url && !preview.error &&
        <LoaderCircle aria-hidden size={16} className="absolute animate-spin text-white drop-shadow" />}
      {mode !== "hover" && <span className="absolute bottom-1 right-1 rounded bg-black/60 text-white p-1">
        {item.has_children ? <Layers size={11} /> : <Play size={11} fill="currentColor" />}
      </span>}
    </button>
    {mode === "open" && <dialog ref={dialog} aria-label={label}
      className="m-auto w-[min(92vw,480px)] rounded-2xl theme-modal shadow-2xl overflow-hidden backdrop:bg-black/65 backdrop:backdrop-blur-sm"
      onKeyDown={e => { if (e.key === "Escape") e.stopPropagation(); }}
      onCancel={e => { e.preventDefault(); close(); }}
      onClick={e => { if (e.target === e.currentTarget) close(); }}>
      <header className="flex gap-3 items-center py-3 px-4">
        <h3 className="font-semibold text-sm truncate">{item.display_name}</h3>
        <span className="text-xs theme-text-muted tabular-nums shrink-0 ml-auto">{duration(item)}</span>
        <button type="button" className="size-8 shrink-0 rounded-full grid place-items-center theme-btn-secondary"
          aria-label="关闭预览" onClick={close}><X size={16} /></button>
      </header>
      <div className="h-[min(74dvh,800px)] bg-black grid place-items-center">
        {preview.error ? <button className="text-white text-sm" onClick={preview.retry}>{preview.error} · 重新加载</button>
          : preview.url ? <video controls autoPlay playsInline src={preview.url} poster={cover.url || undefined}
            onError={preview.fail} className="size-full min-h-0 object-contain" />
          : <LoaderCircle className="animate-spin text-white" aria-label="加载预览" />}
      </div>
    </dialog>}
  </>;
}

function AssetRow({ item, select, matched, source = false }: {
  item: Asset; select: (a: Asset) => void; matched?: boolean; source?: boolean;
}) {
  return <div className="flex gap-3 items-center py-2.5 border-b border-[var(--border-subtle)] last:border-0">
    <Thumbnail item={item} />
    <button className="text-left flex items-center min-w-0 gap-2 flex-1 hover:text-[var(--accent-1)]"
      onClick={() => select(item)}>
      <span className="flex-1 min-w-0">
        <span className="block text-sm font-medium break-all">
          {matched && <span className="badge-emerald rounded px-1.5 py-0.5 mr-1.5 text-xs">匹配</span>}
          {item.display_name}
        </span>
        <span className="block text-xs theme-text-muted mt-1.5 tabular-nums">{item.has_children && "组合 · "}{duration(item)}</span>
        {source && <span className="block text-xs theme-text-muted truncate mt-1" title={item.original_name}>来源：{item.original_name}</span>}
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
        <AssetRow item={first} select={select} source />
        {others.length > 0 && <details className="pl-4">
          <summary className="text-xs cursor-pointer theme-text-accent">其他剪法 · {others.length}</summary>
          {others.map(a => <AssetRow item={a} key={a.id} select={select} source />)}
        </details>}
      </div>)}
      <h3 className="font-semibold text-sm">同源素材</h3>
      {!data.same_origin.length && <p className="text-xs theme-text-muted">暂无已确认的同源剪法</p>}
      {data.same_origin.map(a => <AssetRow key={a.id} item={a} select={select} source />)}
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
  return <section className="space-y-3 mt-3">
    <div className="flex gap-2 justify-between flex-wrap items-center">
      <span className="text-xs theme-text-muted">仅供预览，不影响智能裂变</span>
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
    {data?.items.map(a => <AssetRow key={a.id + "/" + a.segment} item={a} select={select} source />)}
  </section>;
}

function PlayerContent({ item, select, search }: { item: Asset; select: (a: Asset) => void; search: string }) {
  const [detail, setDetail] = useState<AssetDetail>();
  const [error, setError] = useState("");
  const [previewOpen, setPreviewOpen] = useState(false);
  const [showAlternatives, setShowAlternatives] = useState(false);
  useEffect(() => {
    const ctrl = new AbortController();
    library.detail(item, search, ctrl.signal).then(data => {
      if (!ctrl.signal.aborted) setDetail(data);
    }).catch(e => { if (!ctrl.signal.aborted) setError(e.message); });
    return () => ctrl.abort();
  }, [item, search]);
  return <SetPreviewOpen.Provider value={setPreviewOpen}>
    <div className="grid gap-5 md:grid-cols-[minmax(240px,0.85fr)_minmax(300px,1fr)]">
      <div className="rounded-2xl bg-black h-[42vh] md:h-[62vh] flex justify-center items-center overflow-hidden">
        <AssetMedia item={item} player suspended={previewOpen} />
      </div>
      <div className="min-w-0 pb-3 md:max-h-[62vh] md:overflow-y-auto md:pr-2">
        <div className="flex flex-wrap gap-3 justify-between items-center">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="text-sm font-semibold tabular-nums">{duration(item)}</span>
            <span className="theme-text-muted text-xs">裂变引用 {item.usage_count} 次</span>
          </div>
          <DownloadAsset item={item} />
        </div>
        <p className="mt-3 text-xs leading-relaxed theme-text-muted break-all">来源：{item.original_name}</p>
        {item.groups.length > 0 && <div className="flex flex-wrap gap-2 text-xs mt-3">
          {item.groups.map(group => <span key={group} className="badge-slate px-2 py-1 rounded-lg">{group}</span>)}
        </div>}
        {detail && detail.actions.length > 0 && <p className="text-xs theme-text-muted mt-3">
          镜内动作 · {detail.actions.join(" → ")}</p>}
        {error && <p className="text-sm theme-text-muted mt-4">{error}</p>}
        {detail?.parent && <button className="flex items-center text-left break-all text-sm theme-text-accent gap-1 mt-5"
          onClick={() => select(detail.parent!)}><ArrowLeft className="shrink-0" size={15} />
          {item.segment == null ? "查看所属组合" : "查看完整单镜"} · {detail.parent.display_name}</button>}
        {detail && detail.segments.length > 0 && <section className="mt-5">
          <h3 className="text-sm font-semibold">可独立使用的动作</h3>
          {detail.segments.map(part => <AssetRow key={part.segment} item={part} select={select} />)}
        </section>}
        {detail && detail.children.length > 0 && <section className="mt-5">
          <h3 className="text-sm font-semibold">组合内容</h3>
          {detail.children.map(child => <AssetRow key={child.id} item={child} select={select}
            matched={detail.matched_children.includes(child.id)} />)}
        </section>}
        {item.portrait && <Relatives item={item} select={select} />}
        {item.has_profile && !item.portrait && <div className="mt-4">
          <button type="button" aria-expanded={showAlternatives} onClick={() => setShowAlternatives(v => !v)}
            className="inline-flex items-center gap-1 text-sm theme-text-muted hover:text-[var(--accent-1)]">
            <ChevronRight size={15} className={showAlternatives ? "rotate-90" : ""} />{showAlternatives ? "收起" : "查看"}替换候选
          </button>
          {showAlternatives && <Alternatives item={item} select={select} />}
        </div>}
      </div>
    </div>
  </SetPreviewOpen.Provider>;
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
