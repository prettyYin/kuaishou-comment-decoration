import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ArrowLeft, ChevronDown, ChevronRight, Download, Film, FolderOpen, LayoutGrid, LoaderCircle, Search, Trash2 } from "lucide-react";
import { BrandSpuFilterBar } from "@/components/BrandSpuFilterBar";
import { Modal } from "@/components/Modal";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { remix } from "@/lib/clipRemix";
import { percent, seconds, studio, type Output } from "@/lib/clipStudio";

const button = "theme-btn-secondary text-sm px-3 h-9 rounded-xl flex items-center gap-2 disabled:opacity-50";
const input = "theme-input text-sm px-3 h-9 rounded-xl min-w-0";
const select = "theme-select text-sm px-3 h-9 rounded-xl max-w-full";
const states = { ready: "成功", processing: "生成中", queued: "排队中", failed: "失败", cancelled: "已取消" };
const finished = (row: Output) => !["queued","processing"].includes(row.status);
const day = (ago: number) => new Date(Date.now()+8*3600000-ago*86400000).toISOString().slice(0,10);
const failure = (e: unknown) => e instanceof Error ? e.message : "操作失败";

function Media({ id, video = false }: { id: number; video?: boolean }) {
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    const ctrl = new AbortController();
    let link = "";
    (video ? remix.preview : studio.cover)(id, ctrl.signal).then(blob => {
      if (!ctrl.signal.aborted) { link = URL.createObjectURL(blob); setUrl(link); }
    }).catch(e => { if (!ctrl.signal.aborted) setError(failure(e)); });
    return () => { ctrl.abort(); if (link) URL.revokeObjectURL(link); };
  }, [id, video]);
  if (error) return <span className="text-xs">{error}</span>;
  if (!url) return <LoaderCircle size={18} className="animate-spin m-auto" />;
  return video ? <video controls autoPlay playsInline className="w-full max-h-[68vh] bg-black" src={url} /> :
    <img src={url} alt="" className="object-contain h-full w-full" />;
}

export function ClipOutputsPage() {
  const [params, setParams] = useSearchParams();
  const batch = params.get("batch") || "";
  const { can } = useAuth();
  const allowed = can(PERMS.CLIP_LAB_EXPORT);
  const [brand, setBrand] = useState<number | null>(null);
  const [product, setProduct] = useState<number | null>(null);
  const [admin, setAdmin] = useState(false);
  const [mine, setMine] = useState<boolean>();
  const [items, setItems] = useState<Output[]>([]);
  const [opened, setOpened] = useState<string[]>(batch ? [batch] : []);
  const [flat, setFlat] = useState(false);
  const [preview, setPreview] = useState<Output>();
  const [selected, setSelected] = useState<number[]>([]);
  const [filter, setFilter] = useState<Record<string,string>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [retry, setRetry] = useState(0);
  const change = (name: string, value: string) => setFilter(old => ({ ...old, [name]: value }));
  useEffect(() => {
    let active = true, timer = 0;
    setLoading(true);
    async function load() {
      try {
        // The submission link identifies a progress summary. Only the explicit
        // group filter should narrow the user's list to a single batch.
        const result = await studio.outputs({ mine, brand_id: brand || undefined, spu_id: product || undefined });
        if (!active) return;
        setItems(result.items);
        setAdmin(result.admin);
        if (result.items.some(o => !finished(o))) timer = window.setTimeout(load, 2000);
      } catch (e) { if (active) setError(failure(e)); }
      finally { if (active) setLoading(false); }
    }
    load();
    return () => { active = false; clearTimeout(timer); };
  }, [mine, batch, brand, product, retry]);

  async function action(work: () => Promise<unknown>, refresh = false) {
    setError(""); setBusy(true);
    try {
      await work();
      if (refresh) { setSelected([]); setRetry(r => r+1); }
    } catch (e) { setError(failure(e)); }
    finally { setBusy(false); }
  }
  function remove(ids: number[]) {
    if (window.confirm("确认删除 "+ids.length+" 条成片？视频、预览和生成历史将删除，组合可重新生成。累计引用和子成片会保留。"))
      action(() => studio.remove(ids), true);
  }
  const visible = items.filter(o => {
    const date = o.time.slice(0,10);
    return (!filter.text || [o.filename,o.name,"#"+o.id,o.author,o.batch,o.product,o.brand].join(" ").toLowerCase().includes(filter.text.trim().toLowerCase()))
      && (!filter.author || o.user_id === Number(filter.author))
      && (!filter.from || date >= filter.from) && (!filter.to || date <= filter.to)
      && (!filter.source || o.source === Number(filter.source))
      && (!filter.batch || o.batch === filter.batch)
      && (!filter.kind || !!o.parent === (filter.kind === "iteration"))
      && (!filter.min || o.repeat*100 >= Number(filter.min))
      && (!filter.max || o.repeat*100 <= Number(filter.max))
      && (!filter.short || o.seconds >= Number(filter.short))
      && (!filter.long || o.seconds <= Number(filter.long))
      && (!filter.status || o.status === filter.status);
  });
  const currentBatch = batch ? items.filter(o => o.batch === batch) : [];
  const pending = currentBatch.filter(o => !finished(o)).length;
  const completed = currentBatch.filter(o => o.status === "ready").length;
  const failed = currentBatch.filter(o => o.status === "failed").length;
  const cancelled = currentBatch.length - pending - completed - failed;
  const chosen = visible.filter(o => selected.includes(o.id));
  const grouped = new Map<string,Output[]>();
  visible.forEach(o => {
    if (!grouped.has(o.batch)) grouped.set(o.batch,[]);
    grouped.get(o.batch)!.push(o);
  });
  const selectAll = (rows: Output[], add: boolean) => {
    const ids = rows.map(o => o.id);
    setSelected(old => add ? Array.from(new Set([...old,...ids])) : old.filter(id => !ids.includes(id)));
  };
  function list(rows: Output[]) {
    return <div className="grid gap-3 md:grid-cols-2 2xl:grid-cols-3">
      {rows.map(o => <article key={o.id} className="glass-panel rounded-2xl p-3 flex gap-3 min-w-0">
        <button className="w-24 h-40 shrink-0 rounded-lg bg-black/90 text-white grid place-items-center overflow-hidden relative"
          disabled={o.status !== "ready"} title="预览成片" onClick={() => setPreview(o)}>
          {o.status === "ready" ? <Media id={o.id} /> : <Film size={22} />}
          <span className="absolute bottom-1 right-1 text-xs px-1 bg-black/70 rounded">{seconds(o.seconds)}</span>
        </button>
        <div className="min-w-0 flex-1 text-xs theme-text-muted space-y-2">
          <label className="flex items-start gap-2 text-sm font-medium theme-text-main">
            <input type="checkbox" className="mt-1 accent-[var(--accent-1)]" checked={selected.includes(o.id)}
              onChange={e => selectAll([o],e.target.checked)} />
            <span className="break-all">{o.filename || o.product+" · #"+o.id}</span>
          </label>
          <p>{o.author} · {o.time.replace("T"," ").slice(0,16)}</p>
          <p className="truncate" title={o.name}>#{o.id} · {o.parent ? "迭代自 #"+o.parent : o.name}</p>
          <p><strong className="theme-text-accent text-base">{percent(o.repeat)}</strong> 重复 · 替换 {o.replaced} 处</p>
          {o.trial && <span className="badge-amber px-1.5 rounded inline-block">开发对照</span>}
          {o.status !== "ready" && <p>{o.paused ? "空间不足，已暂停" : states[o.status]} {!finished(o) && o.progress+"%"} {o.error}</p>}
          <div className="flex items-center gap-3 flex-wrap theme-text-accent">
            {o.status === "ready" && <>
              <Link to={"/clip-lab/remix/"+o.source+"/"+o.id}>对照</Link>
              {allowed && <><Link to={"/clip-lab/remix/"+o.source+"?parent="+o.id}>迭代</Link>
                <button disabled={busy} onClick={() => action(() => remix.download(o.id))}>下载</button></>}
            </>}
            {o.manageable && allowed && <>
              {o.status === "queued" && <button disabled={busy} onClick={() => action(() => studio.manage(o.id,"cancel"),true)}>取消排队</button>}
              {o.status === "failed" && <button disabled={busy} onClick={() => action(() => studio.manage(o.id,"retry"),true)}>重试</button>}
              {finished(o) && <button className="theme-text-muted" disabled={busy} onClick={() => remove([o.id])}>删除</button>}
            </>}
          </div>
        </div>
      </article>)}
    </div>;
  }
  const pick = (key: string, label: string, values: Map<string|number,string>) =>
    <select className={select} aria-label={label} value={filter[key] || ""} onChange={e => change(key,e.target.value)}>
      <option value="">{label}</option>
      {Array.from(values).map(([v,label]) => <option key={v} value={v}>{label}</option>)}
    </select>;
  return <div className="space-y-5 theme-text-main">
    <header className="flex flex-wrap gap-3 items-center">
      <h1 className="font-bold text-2xl mr-auto">裂变成片库</h1>
      <Link className={button} to="/clip-lab/sources"><ArrowLeft size={15} />成片库</Link>
      <Link className={button} to="/clip-lab/library">原料库</Link>
    </header>
    <BrandSpuFilterBar brandId={brand} spuId={product} onChange={(b,p) => { setBrand(b); setProduct(p); }} />
    <div className="flex flex-wrap gap-2 items-center text-sm">
      <label className="relative flex-1 basis-52"><Search size={15} className="absolute left-3 top-2.5 theme-text-muted" />
        <input type="search" className={input+" pl-9 w-full"} placeholder="文件名、原片、用户或编号" value={filter.text || ""}
          onChange={e => change("text",e.target.value)} /></label>
      <select className={select} value={(mine ?? !admin) ? "mine" : "all"} onChange={e => setMine(e.target.value === "mine")}>
        <option value="mine">我生成的</option><option value="all">授权范围内全部</option>
      </select>
      {pick("author","全部用户",new Map(items.map(o => [o.user_id,o.author])))}
      <button className={button} onClick={() => setFilter({...filter, from: day(0), to: day(0)})}>今天</button>
      <button className={button} onClick={() => setFilter({...filter, from: day(6), to: day(0)})}>近 7 天</button>
      <input className={input} aria-label="起始日期" type="date" value={filter.from || ""} onChange={e => change("from",e.target.value)} />
      至<input className={input} aria-label="结束日期" type="date" value={filter.to || ""} onChange={e => change("to",e.target.value)} />
      <button className="theme-text-accent" onClick={() => { setFilter({}); setBrand(null); setProduct(null); setParams({}); }}>重置</button>
    </div>
    <details className="text-sm"><summary className="cursor-pointer theme-text-muted">高级筛选</summary>
      <div className="flex gap-2 flex-wrap mt-3 items-center">
        {pick("source","全部原片",new Map(items.map(o => [o.source,o.name])))}
        {pick("batch","全部批次",new Map(items.map(o => [o.batch,o.batch.slice(0,8)])))}
        {pick("kind","全部类型",new Map([["new","裂变"],["iteration","迭代"]]))}
        {pick("status","全部状态",new Map(Object.entries(states)))}
        {[["min","最低 %"],["max","最高 %"],["short","最短秒数"],["long","最长秒数"]].map(([key,label]) =>
          <input type="number" key={key} placeholder={label} aria-label={label} min="0" className={input+" w-28"}
            value={filter[key] || ""} onChange={e => change(key,e.target.value)} />)}
      </div>
    </details>
    {currentBatch.length > 0 && (!filter.batch || filter.batch === batch) &&
      <div className="badge-crimson rounded-xl p-3 text-sm flex flex-wrap items-center gap-x-5 gap-y-2">
        <span role="status">本次生成 {currentBatch.length} 条 · 已成功 {completed} 条
          {pending > 0 && ` · 剩余 ${pending} 条`}
          {failed > 0 && ` · 失败 ${failed} 条`}
          {cancelled > 0 && ` · 已取消 ${cancelled} 条`}
        </span>
        <button className="underline" onClick={() => { setSelected([]); change("batch", filter.batch ? "" : batch); }}>
          {filter.batch ? "查看全部批次" : "只看本批"}
        </button>
      </div>}
    <div className="flex items-center gap-3 flex-wrap text-sm">
      <label><input type="checkbox" checked={!!visible.length && chosen.length === visible.length} onChange={e => selectAll(visible,e.target.checked)} /> 全选</label>
      <span className="theme-text-muted mr-auto">共 {visible.length} 条 · 已选 {chosen.length} 条</span>
      {allowed && <>
        <button className={button} disabled={busy || !chosen.length || chosen.some(o => o.status !== "ready")}
          onClick={() => action(() => studio.zip(chosen.map(o => o.id)))}><Download size={14} />批量下载</button>
        <button className={button} disabled={busy || !chosen.length || chosen.some(o => !o.manageable || !finished(o))}
          onClick={() => remove(chosen.map(o => o.id))}><Trash2 size={14} />删除</button>
      </>}
      <button className={button} onClick={() => setFlat(!flat)}>{flat ? <FolderOpen size={15} /> : <LayoutGrid size={15} />}{flat ? "按批次" : "平铺"}</button>
    </div>
    {error && <p className="badge-amber text-sm rounded-xl p-3">{error}</p>}
    {!visible.length && <section className="glass-panel py-16 text-center rounded-2xl">
      <Film className="mx-auto theme-text-muted mb-3" size={30} />
      <p>{loading ? "正在加载…" : items.length ? "没有符合筛选条件的成片" : "暂无裂变成片"}</p>
      {!loading && <Link className="text-sm theme-text-accent mt-3 inline-block" to="/clip-lab/sources">去成片库选择原片</Link>}
    </section>}
    {flat ? list(visible) : Array.from(grouped).map(([key,rows]) => <section key={key} className="space-y-3">
      <div className="glass-panel px-4 py-3 flex gap-3 items-center rounded-xl text-sm">
        <input type="checkbox" aria-label="全选本批" checked={rows.every(o => selected.includes(o.id))}
          onChange={e => selectAll(rows,e.target.checked)} />
        <button className="flex flex-1 min-w-0 gap-3 items-center flex-wrap" onClick={() => setOpened(old => old.includes(key) ? old.filter(k => k !== key) : [...old,key])}>
          {opened.includes(key) ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
          <strong className="truncate">{rows[0].name}</strong><span>{rows[0].author}</span>
          <span className="theme-text-muted">{rows[0].time.replace("T"," ").slice(0,16)} · {key.slice(0,8)}</span>
          <span className="theme-text-accent ml-auto">成功 {rows.filter(o => o.status==="ready").length} / {rows.length}</span>
        </button>
      </div>
      {opened.includes(key) && list(rows)}
    </section>)}
    {preview && <Modal open title={preview.filename || "预览成片"} onClose={() => setPreview(undefined)}>
      <div className="mb-3 flex justify-end">
        <Link to={"/clip-lab/precheck?output=" + preview.id} className="theme-btn-primary text-sm rounded-xl px-4 py-2">送去预审</Link>
      </div>
      <Media id={preview.id} video />
    </Modal>}
  </div>;
}
