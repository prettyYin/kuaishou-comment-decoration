import { useClipUploads } from "@/components/ClipUploadQueue";
import { ImportProgress, SourceImport } from "@/components/clip-lab/SourceImport";
import { clipApi } from "@/lib/clipLab";
import { useCatalogDelete } from "@/components/clip-lab/useCatalogDelete";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowLeft, ChevronLeft, ChevronRight, Clapperboard, Inbox, Layers, ListChecks,
  LoaderCircle, Play, Upload, RefreshCw, Search, X,
} from "lucide-react";
import { BrandSpuFilterBar } from "@/components/BrandSpuFilterBar";
import { Modal } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { AssetMedia, DownloadAsset, LibraryPlayer, duration } from "@/components/clip-lab/LibraryPlayer";
import { library, type Asset, type LibraryImport } from "@/lib/clipLibrary";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import type { BrandTreeItem, PaginatedResponse } from "@/types/api";

const categories = ["全部原料", "使用演示", "爆款美好妆造", "产品质地展示", "产品展示", "功效测试",
  "妆效展示", "痛点展示", "效果对比", "彩妆演示", "校色原理", "人物讲解", "情绪与态度", "开场引导",
  "KOL/KOC推荐", "一镜到底", "街头采访", "福利促销", "未分类"];
const states = { queued: "等待入库", processing: "正在入库", partial: "部分成功", ready: "已完成", failed: "入库失败" };
const button = "theme-btn-secondary text-sm rounded-xl px-3 h-9 inline-flex items-center justify-center gap-1.5 disabled:opacity-40";
const initial = { brand: null as number | null, spu: null as number | null, category: "", subtype: "",
  source: undefined as number | undefined, name: "", search: "", page: 1 };
const busy = (row: LibraryImport) => ["queued", "processing"].includes(row.status);
const retryable = (row: LibraryImport) => ["failed", "partial"].includes(row.status);

function Card({ item, show, filter, check }: { item: Asset; show: () => void; filter: () => void;
  check: ReturnType<typeof useCatalogDelete>["check"] }) {
  const label = item.subtype || item.category;
  return <article className="relative glass-panel min-w-0 rounded-2xl overflow-hidden flex flex-col">
    {check(item, item.display_name)}
    <button type="button" aria-label={"预览 " + item.display_name} onClick={show}
      className="relative isolate group flex items-center justify-center w-full overflow-hidden bg-slate-950 aspect-[1.55]">
      <AssetMedia item={item} />
      <span className="absolute inset-0 bg-gradient-to-t from-black/50 via-transparent to-black/10" />
      <span className="absolute top-3 left-3 text-xs rounded-lg bg-black/55 text-white px-2 py-1">{label}</span>
      <span className="relative bg-black/35 text-white rounded-full size-11 border border-white/60 grid place-items-center transition group-hover:scale-110 group-hover:bg-black/65">
        <Play size={17} fill="currentColor" className="ml-0.5" />
      </span>
      <span className="absolute font-medium text-xs text-white right-3 bottom-3 tabular-nums">{duration(item)}</span>
    </button>
    <div className="p-4 flex flex-col gap-2 flex-1">
      <button onClick={show} className="break-all text-left text-[15px] leading-snug font-semibold hover:text-[var(--accent-1)]">
        {item.display_name}
      </button>
      <button title={"按来源筛选 · " + item.original_name} onClick={filter}
        className="text-xs theme-text-muted hover:underline truncate text-left">来源：{item.original_name}</button>
      <div className="flex items-center flex-wrap gap-x-2 gap-y-1 text-xs theme-text-muted">
        <span>裂变引用 {item.usage_count} 次</span>
        {item.person && <span>{item.person}</span>}
      </div>
      <div className="flex items-center gap-2 pt-2 mt-auto">
        <button className={button + " flex-1"} onClick={show}>
          {item.has_children ? <Layers size={15} /> : <Play size={14} />}
          {item.has_children ? "展开组合" : "查看原料"}
        </button>
        <DownloadAsset item={item} compact />
      </div>
    </div>
  </article>;
}

export function ClipLibraryPage() {
  const [filter, setFilter] = useState(initial);
  const [result, setResult] = useState<PaginatedResponse<Asset>>();
  const [imports, setImports] = useState<LibraryImport[]>([]);
  const [importsPage, setImportsPage] = useState(1);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<Asset>();
  const [panel, setPanel] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [retrying, setRetrying] = useState(false);
  const { showToast } = useToast();
  const [tree, setTree] = useState<BrandTreeItem[]>([]);
  const { can, user } = useAuth();
  const { batch, busy: uploading } = useClipUploads();
  const uploaded = batch?.destination === "material"
    ? batch.items.filter(item => item.state === "done" || item.state === "duplicate").length : 0;
  const [files, setFiles] = useState<File[] | null>(null);
  const [batchId, setBatchId] = useState<string>();
  const allowRetry = can(PERMS.CLIP_LAB_IMPORT);
  const failed = imports.filter(retryable);
  const active = imports.filter(busy);
  const pages = Math.ceil((result?.total ?? 0) / 12);
  const update = (change: Partial<typeof initial>) => {
    setResult(undefined);
    setFilter(old => ({ ...old, page: 1, ...change }));
  };
  const reload = () => setRefresh(n => n + 1);
  const deletion = useCatalogDelete("assets", result?.items, filter, () => {
    setSelected(undefined);
    reload();
  });
  useEffect(() => {
    const ctrl = new AbortController();
    const { signal } = ctrl;
    const scope = { brand_id: filter.brand ?? undefined, spu_id: filter.spu ?? undefined };
    let timer: number;
    async function load() {
      try {
        const [res, records] = await Promise.all([
          library.list({ ...scope, page: filter.page, search: filter.search.trim(), source_id: filter.source,
            category: filter.category, subtype: filter.subtype }, signal),
          library.imports({ ...scope, page: importsPage, batch_id: batchId }, signal),
        ]);
        if (signal.aborted) return;
        if (!res.items.length && filter.page > 1) {
          update({ page: Math.max(1, Math.ceil(res.total / 12)) });
          return;
        }
        setResult(res);
        setImports(records);
        setError("");
        timer = window.setTimeout(load, records.some(busy) ? 2000 : 15000);
      } catch (e) {
        if (!signal.aborted) setError(e instanceof Error ? e.message : "原料加载失败");
      }
    }
    timer = window.setTimeout(load, filter.search ? 230 : 0);
    return () => { ctrl.abort(); window.clearTimeout(timer); };
  }, [filter, importsPage, refresh, uploaded, batchId]);
  async function retry(rows: LibraryImport[]) {
    setRetrying(true);
    try {
      const ids = rows.filter(row => row.stage === "catalog").map(row => row.id);
      let queued = ids.length ? (await library.retry(ids)).queued : 0;
      for (const row of rows) if (row.stage === "analysis") {
        await clipApi.retry(row.source_id);
        queued++;
      }
      showToast("已重新排队 " + queued + " 条入库任务", "success");
      reload();
    } catch (e) { showToast(e instanceof Error ? e.message : "重试失败", "error"); }
    finally { setRetrying(false); }
  }

  return <div className="space-y-5 theme-text-main" onDragOver={e => e.preventDefault()} onDrop={e => {
    e.preventDefault();
    if (allowRetry && !uploading && !files && e.dataTransfer.files.length) setFiles(Array.from(e.dataTransfer.files));
  }}>
    <header className="flex flex-wrap items-center gap-4 justify-between">
      <div>
        <h1 className="font-bold text-2xl">原料库</h1>
        <p className="text-sm theme-text-muted mt-1.5">按动作查找完整演示，展开组合可单独预览和导出子镜。</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Link className={button} to="/clip-lab/sources"><ArrowLeft size={15} />成片库</Link>
        <Link className={button} to="/clip-lab/outputs">裂变成片库</Link>
        {deletion.bulk}
        <button className={button} onClick={() => { setPanel(true); reload(); }}><ListChecks size={16} />入库记录
          {failed.length > 0 ? <span className="badge-amber rounded-md px-1.5 text-xs">{failed.length} 异常</span> :
            active.length > 0 ? <LoaderCircle className="animate-spin" size={14} /> : null}
        </button>
        {allowRetry && <button className="theme-btn-primary inline-flex gap-2 items-center font-medium text-sm rounded-xl px-4 h-10 disabled:opacity-50"
          disabled={uploading} onClick={() => setFiles([])}><Upload size={16} />{uploading ? "正在上传" : "导入原料视频"}</button>}
      </div>
    </header>
    <BrandSpuFilterBar onTreeLoaded={setTree} brandId={filter.brand} spuId={filter.spu} onChange={(brand, spu) => {
      setImportsPage(1); setImports([]); update({ brand, spu, source: undefined, name: "" });
    }} />
    <ImportProgress material onFilter={id => {
      setBatchId(id); setImportsPage(1); setImports([]); setPanel(true);
      if (batch) setFilter({ ...initial, brand: batch.brandId, spu: batch.spuId });
    }} />
    {files && <SourceImport material tree={tree} initialFiles={files} selectedBrand={filter.brand} selectedSpu={filter.spu}
      memoryKey={"clip-lab:last-material-spu:" + user?.id} onClose={() => setFiles(null)}
      onSubmit={(brand, spu) => {
        setImportsPage(1); setImports([]); setFilter({ ...initial, brand, spu }); setFiles(null);
      }} />}
    <section className="space-y-4">
      <div className="flex gap-2 flex-wrap items-center">
        <h2 className="mr-auto text-base font-semibold inline-flex items-center gap-2">
          <Clapperboard size={18} className="theme-text-accent" />素材列表
          {result && <span className="theme-text-muted font-normal text-sm">{result.total} 条</span>}
        </h2>
        <div className="relative w-full sm:w-80 max-sm:order-last">
          <Search size={16} className="absolute top-3 left-3 theme-text-muted" />
          <input aria-label="搜索原料" type="search" className="theme-input h-10 w-full text-sm rounded-xl !pl-9 pr-3"
            placeholder="搜索动作、部位或工具，空格组合检索" maxLength={160}
            value={filter.search} onChange={e => update({ search: e.target.value })} />
        </div>
        <button type="button" className={button} aria-label="刷新原料" onClick={reload}><RefreshCw size={15} /></button>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {categories.map((name, i) => {
          const value = i ? name : "";
          const chosen = filter.category === value;
          return <button type="button" key={name} aria-pressed={chosen}
            className={"text-sm font-medium px-3.5 py-2 rounded-xl " + (chosen ? "theme-btn-primary" : "theme-btn-secondary")}
            onClick={() => update({ category: value, subtype: "" })}>{name}</button>;
        })}
        {filter.category === "爆款美好妆造" &&
          <select aria-label="妆造子类" className="theme-select h-9 px-2 rounded-lg text-sm"
            value={filter.subtype} onChange={e => update({ subtype: e.target.value })}>
            <option value="">全部子类</option><option>状态展示</option><option>妆前妆后</option>
          </select>}
        {filter.source && <button className={button + " max-w-full"} onClick={() => update({ source: undefined, name: "" })}>
          <span className="truncate">来源：{filter.name}</span><X size={13} /></button>}
        {(filter.search || filter.source || filter.category) && <button className="text-xs theme-text-accent px-2"
          onClick={() => update({ ...initial, brand: filter.brand, spu: filter.spu })}>清空筛选</button>}
      </div>
      {error ? <div className="glass-panel p-8 rounded-2xl text-center">{error}
        <button onClick={reload} className="ml-3 theme-text-accent">重试</button></div> :
        !result ? <div className="grid place-items-center h-56"><LoaderCircle className="animate-spin" /></div> :
        !result.items.length ? <div className="glass-panel rounded-2xl py-20 px-6 text-center">
          <Inbox size={34} className="mx-auto theme-text-muted mb-4" />
          {filter.search || filter.source || filter.category || filter.page > 1 ? <>
            <h3 className="font-medium">没有符合条件的原料</h3>
            <button className="theme-text-accent text-sm mt-2" onClick={() => update({ ...initial, brand: filter.brand, spu: filter.spu })}>查看全部原料</button>
          </> : <>
            <h3 className="font-medium">暂无可用原料</h3>
            <p className="text-sm theme-text-muted mt-2">导入视频后自动切割并入库，可在入库记录中校对切点。</p>
          </>}
        </div> :
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
          {result.items.map(item => <Card key={item.id} item={item} check={deletion.check} show={() => setSelected(item)}
            filter={() => update({ source: item.source_id, name: item.original_name })} />)}
        </div>}
      {pages > 1 && <div className="flex items-center justify-center gap-3 text-sm">
        <button className={button} disabled={filter.page === 1} onClick={() => update({ page: filter.page-1 })}><ChevronLeft size={14} />上一页</button>
        {filter.page} / {pages}
        <button className={button} disabled={filter.page >= pages} onClick={() => update({ page: filter.page+1 })}>下一页<ChevronRight size={14} /></button>
      </div>}
    </section>
    {selected && <LibraryPlayer initial={selected} search={filter.search} close={() => setSelected(undefined)} remove={deletion.single} />}
    {panel && <Modal open onClose={() => { setPanel(false); setBatchId(undefined); setImportsPage(1); }} title={batchId ? "本批入库记录" : "入库记录"}
      subtitle="视频切割后自动入库。需要调整时，可校对整条视频的切点，保存后自动更新原料。">
      {allowRetry && failed.length > 0 && <button className={button} disabled={retrying}
        onClick={() => retry(failed)}>重试本页异常项（{failed.length}）</button>}
      {!imports.length && <p className="my-5 text-sm theme-text-muted">暂无入库记录</p>}
      {imports.map(row => <div key={row.stage + row.id} className="py-4 border-b border-[var(--border-subtle)] last:border-0">
        <p className="break-all text-sm font-medium">{row.original_name}</p>
        <div className="flex flex-wrap gap-2 items-center mt-2 text-xs">
          <span className={(retryable(row) ? "badge-amber" : row.status === "ready" ? "badge-emerald" : "badge-slate") + " rounded-md px-2 py-1"}>
            {row.stage === "analysis" ? (row.status === "failed" ? "切割失败" : row.status === "queued" ? "等待切割" : "自动切割中")
              : states[row.status]} {busy(row) && row.progress + "%"}</span>
          {row.stage === "catalog" && !busy(row) && <span className="theme-text-muted">已收录 {row.count} 条（含子镜）</span>}
          {row.can_review && <Link className="ml-auto theme-text-accent hover:underline"
            to={"/clip-lab/review/" + row.source_id}>校对切点</Link>}
          {allowRetry && retryable(row) && <button disabled={retrying} className="ml-auto theme-text-accent" onClick={() => retry([row])}>重试</button>}
        </div>
        {row.errors.map((msg, i) => <p key={i} className="mt-2 text-xs theme-text-muted">{msg}</p>)}
      </div>)}
      {(importsPage > 1 || imports.length === 50) && <div className="flex gap-3 justify-center items-center">
        <button className={button} disabled={importsPage === 1} onClick={() => setImportsPage(n => n-1)}>上一页</button>
        {importsPage}
        <button className={button} disabled={imports.length < 50} onClick={() => setImportsPage(n => n+1)}>下一页</button>
      </div>}
    </Modal>}
  </div>;
}
