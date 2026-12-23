import { useCatalogDelete } from "@/components/clip-lab/useCatalogDelete";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  ChevronLeft, ChevronRight, Clapperboard, Film, Library, Play, RefreshCw, Search,
  Replace, Settings2, SlidersHorizontal, Upload, X,
} from "lucide-react";
import { BrandSpuFilterBar } from "@/components/BrandSpuFilterBar";
import { useClipUploads } from "@/components/ClipUploadQueue";
import { RemixActions, useQuickRemix } from "@/components/clip-lab/QuickRemix";
import { formatBytes, ImportProgress, SourceImport } from "@/components/clip-lab/SourceImport";
import { Modal } from "@/components/Modal";
import { VolcSettings } from "@/components/clip-lab/VolcSettings";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { clipApi, type ClipFilters, type ClipSource } from "@/lib/clipLab";
import { PERMS } from "@/lib/permissions";
import type { BrandTreeItem, PaginatedResponse } from "@/types/api";

const states = {
  queued: ["等待分析", "badge-slate"], processing: ["检测中", "badge-amber"],
  ready: ["已完成", "badge-emerald"], failed: ["分析失败", "badge-rose"],
};
const pageSize = 12;
const input = "theme-input rounded-xl text-sm h-9 px-3 min-w-0";
const action = "theme-btn-secondary text-sm px-3 h-9 rounded-xl inline-flex items-center gap-2 disabled:opacity-40";
const reset = { brand: null as number | null, spu: null as number | null, search: "", status: "", from: "", to: "", batch: "", creator: "", page: 1 };

function duration(ms: number) {
  const n = Math.floor(ms / 1000);
  return Math.floor(n / 60) + ":" + String(n % 60).padStart(2, "0") + "." + Math.floor(ms % 1000 / 100);
}

function Media({ id, player = false }: { id: number; player?: boolean }) {
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    let objectUrl = "";
    (player ? clipApi.preview : clipApi.cover)(id, controller.signal).then(blob => {
      if (!controller.signal.aborted) {
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      }
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [id, player]);

  if (player) return url && !failed ?
    <video className="w-full rounded-xl bg-black max-h-[66vh]" controls autoPlay playsInline src={url} onError={() => setFailed(true)} /> :
    <div className="text-center py-16">{failed ? "预览加载失败，请重试" : "正在载入视频…"}</div>;
  return url ? <img alt="" src={url} className="size-full object-cover" /> : <Film size={16} />;
}

export function ClipSourcesPage() {
  const { can, user } = useAuth();
  const quick = useQuickRemix();
  const { showToast } = useToast();
  const { batch, busy } = useClipUploads();
  const allowImport = can(PERMS.CLIP_LAB_IMPORT);
  const developer = user?.clip_lab_dev;
  const canConfigure = user?.roles?.includes("super_admin") && developer;
  const [settings, setSettings] = useState(() => new URLSearchParams(location.search).get("settings") === "volcengine");
  const [tree, setTree] = useState<BrandTreeItem[]>([]);
  const [files, setFiles] = useState<File[] | null>(null);
  const [preview, setPreview] = useState<ClipSource | null>(null);
  const [filter, setFilter] = useState(reset);
  const [more, setMore] = useState(false);
  const [options, setOptions] = useState<ClipFilters>({ creators: [], batches: [] });
  const [error, setError] = useState("");
  const [result, setResult] = useState<PaginatedResponse<ClipSource>>();
  const [revision, setRevision] = useState(0);
  const refresh = () => setRevision(n => n + 1);
  const imported = batch?.items.filter(item => item.state === "done" || item.state === "duplicate").length;
  const update = (change: Partial<typeof reset>) => setFilter(prev => ({ ...prev, page: 1, ...change }));
  const filtered = filter.search || filter.status || filter.batch || filter.from || filter.to || filter.creator || filter.brand;
  const pages = Math.max(1, Math.ceil((result?.total || 0) / pageSize));
  const noUpload = busy || !allowImport;
  const deletion = useCatalogDelete("sources", result?.items, filter, count => {
    setPreview(null);
    if (result && (result.total - count) <= (filter.page - 1) * pageSize && filter.page > 1) update({ page: filter.page - 1 });
    refresh();
  });


  useEffect(() => {
    if (!more) return;
    const controller = new AbortController();
    clipApi.filters(controller.signal).then(setOptions).catch(() => {
      if (!controller.signal.aborted) showToast("未能加载导入记录，请重新打开筛选", "warning");
    });
    return () => controller.abort();
  }, [more, imported, revision, showToast]);

  useEffect(() => {
    const controller = new AbortController();
    let timer: number;
    const load = async () => {
      try {
        const response = await clipApi.list({
          page: filter.page, page_size: pageSize, search: filter.search.trim(), status: filter.status,
          brand_id: filter.brand ?? undefined, spu_id: filter.spu ?? undefined, created_by: filter.creator,
          date_from: filter.from, date_to: filter.to, batch_id: filter.batch,
        }, controller.signal);
        if (controller.signal.aborted) return;
        setResult(response);
        setError("");
        if (response.items.some(s => ["queued", "processing"].includes(s.status)) || busy ||
          ["processing", "queued"].includes(filter.status)) timer = window.setTimeout(load, 1600);
      } catch (e) {
        if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "成片加载失败");
      }
    };
    timer = window.setTimeout(load, filter.search ? 250 : 0);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [filter, revision, busy, imported, user?.id]);

  async function retry(id: number) {
    try { await clipApi.retry(id); refresh(); }
    catch (e) { showToast(e instanceof Error ? e.message : "重试失败", "error"); }
  }

  return <div className="space-y-5 theme-text-main" onDragOver={e => e.preventDefault()}
    onDrop={e => {
      e.preventDefault();
      if (files) return;
      if (!noUpload && e.dataTransfer.files.length) setFiles(Array.from(e.dataTransfer.files));
    }}>
    <header className="flex flex-wrap items-center justify-between gap-4">
      <div>
        <h1 className="text-2xl font-bold flex gap-3 items-center">成片库
          {developer && <span className="text-xs rounded-full font-medium border badge-crimson px-2 py-0.5">开发模式</span>}
        </h1>
        <p className="mt-1.5 text-sm theme-text-muted">导入成片后自动检测镜头{developer ? "，完成后可逐帧校对和试导出。" : "，完成后可预览视频。"}</p>
      </div>
      <div className="flex items-center flex-wrap gap-2">
        <Link to="/clip-lab/library" className={action}><Library size={16} />原料库</Link>
        <Link to="/clip-lab/outputs" className={action}><Replace size={16} />裂变成片库</Link>
        {canConfigure && <button type="button" className={action} onClick={() => setSettings(true)}>
          <Settings2 size={16} />去字幕配置</button>}
        {deletion.bulk}
        {allowImport && <button className="theme-btn-primary inline-flex gap-2 items-center font-medium text-sm rounded-xl px-5 h-10 disabled:opacity-50"
        onClick={() => setFiles([])} disabled={busy}><Upload size={16} />{busy ? "正在上传" : "批量导入"}</button>}
      </div>
    </header>
    {canConfigure && settings && <VolcSettings onClose={() => setSettings(false)} />}

    <ImportProgress onFilter={id => setFilter({ ...reset, batch: id })} />
    <BrandSpuFilterBar brandId={filter.brand} spuId={filter.spu} onTreeLoaded={setTree}
      onChange={(brand, spu) => update({ brand, spu })} />

    <section className="glass-panel rounded-2xl overflow-hidden">
      <div className="flex flex-wrap gap-2 items-center px-4 py-4">
        <h2 className="font-semibold flex items-center gap-2 mr-auto">
          <Clapperboard size={17} className="theme-text-accent" />成片列表
          <span className="text-xs theme-text-muted font-normal">{result && (result.total + " 条")}</span>
        </h2>
        <div className="relative">
          <Search size={15} className="absolute left-3 top-2.5 theme-text-muted" />
          <input type="search" className={input + " w-44 !pl-9"} aria-label="搜索文件名" placeholder="搜索文件名"
            value={filter.search} onChange={e => update({ search: e.target.value })} />
        </div>
        <select aria-label="处理状态" className="theme-select text-sm rounded-xl h-9 px-2" value={filter.status} onChange={e => update({ status: e.target.value })}>
          <option value="">全部状态</option>
          {Object.entries(states).map(([key, [label]]) => <option key={key} value={key}>{label}</option>)}
        </select>
        <button className={action} aria-expanded={more} onClick={() => setMore(!more)}>
          <SlidersHorizontal className={more || filter.creator || filter.from || filter.to ? "theme-text-accent" : ""} size={15} />筛选
        </button>
        <button title="刷新" aria-label="刷新" className={action} onClick={refresh}><RefreshCw size={15} /></button>
        {filtered && <button className="text-xs theme-text-accent px-1" onClick={() => setFilter(reset)}>重置</button>}
      </div>
      {more && <div className="text-sm flex flex-wrap items-center gap-2 px-4 pb-4">
        导入时间
        <input className={input} aria-label="开始日期" type="date" value={filter.from} max={filter.to} onChange={e => update({ from: e.target.value })} />
        至
        <input className={input} aria-label="结束日期" type="date" value={filter.to} min={filter.from} onChange={e => update({ to: e.target.value })} />
        <select className="theme-select rounded-xl h-9 px-2" aria-label="导入人" value={filter.creator} onChange={e => update({ creator: e.target.value })}>
          <option value="">全部导入人</option>
          {options.creators.map(c => <option key={c.id} value={c.id}>{c.name}{user?.id === c.id ? "（我）" : ""}</option>)}
        </select>
        <select aria-label="导入批次" className="theme-select rounded-xl h-9 px-2 max-w-full" value={filter.batch} onChange={e => update({ batch: e.target.value })}>
          <option value="">全部批次</option>
          {filter.batch && !options.batches.some(b => b.id === filter.batch) && <option value={filter.batch}>{filter.batch.slice(0, 8)}</option>}
          {options.batches.map(b => <option key={b.id} value={b.id}>{new Date(b.created_at).toLocaleString("zh-CN")} · {b.count} 条 · {b.id.slice(0, 8)}</option>)}
        </select>
      </div>}
      {filter.batch && <button title={filter.batch} className="ml-4 mb-3 badge-sky inline-flex items-center gap-2 px-2 py-1 rounded-lg text-xs" onClick={() => update({ batch: "" })}>
        批次 {filter.batch.slice(0, 8)}<X size={13} />
      </button>}
      {error ? <div className="text-center p-12 text-sm">{error} <button onClick={refresh} className="theme-text-accent">重新加载</button></div> :
        !result ? <div className="p-16 text-center theme-text-muted text-sm">正在加载成片…</div> :
        !result.items.length ? <div className="px-4 pb-4">
          <button disabled={noUpload || Boolean(filtered)} onClick={() => setFiles([])}
            className="w-full rounded-xl border border-dashed border-[var(--border-strong)] flex flex-col items-center justify-center py-14 gap-2 enabled:hover:bg-[var(--surface-hover)]">
            <span className="p-3.5 badge-crimson border rounded-2xl mb-2">{filtered ? <Search /> : <Upload size={25} />}</span>
            <span className="font-semibold">{filtered ? "没有符合条件的成片" : busy ? "文件正在上传" : allowImport ? "拖入视频，或点击选择成片" : "暂无成片"}</span>
            <span className="text-xs theme-text-muted">{filtered ? "可以重置筛选条件再查看" : "原片保留在本机 · 支持 MP4、MOV、MKV、WebM 等格式"}</span>
          </button>
        </div> :
        <div className="overflow-auto">
          <table className="w-full text-left text-sm whitespace-nowrap">
            <thead className="theme-table-head text-xs">
              <tr>{["成片", "品牌 / 商品", "处理状态", "镜头数", "导入时间", "操作"].map(title =>
                <th className="px-4 py-3 font-medium" key={title}>{title}</th>)}</tr>
            </thead>
            <tbody>{result.items.map(s => {
              const ready = s.status === "ready";
              const [label, badge] = states[s.status];
              return <tr key={s.id} className="border-b border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] transition-colors">
                <td className="relative px-4 py-3">
                  {deletion.check(s, s.original_name)}
                  <button onClick={() => setPreview(s)} className="flex gap-3 items-center text-left group">
                    <span className="relative w-11 h-14 rounded-lg grid place-items-center overflow-hidden bg-[var(--surface-inset)] theme-text-muted">
                      {ready ? <><Media id={s.id} /><span className="absolute inset-0 grid place-items-center opacity-0 group-hover:opacity-100 bg-black/40 text-white"><Play size={16} /></span></> : <Film size={16} />}
                    </span>
                    <span><span className="block max-w-40 xl:max-w-56 truncate font-medium" title={s.original_name}>{s.original_name}</span>
                      <span className="block text-xs theme-text-muted mt-1 tabular-nums">{ready && duration(s.duration_ms) + " · "}{formatBytes(s.size_bytes)}</span>
                    </span>
                  </button>
                </td>
                <td className="px-4"><div className="max-w-32 truncate" title={s.spu_name}>{s.spu_name}</div><div className="text-xs mt-1 theme-text-muted">{s.brand_name}</div></td>
                <td className="px-4"><span className={"text-xs rounded-full px-2 py-1 border " + badge}>{label}{s.status === "processing" && " " + s.progress + "%"}</span>
                  {s.error && <p className="text-xs max-w-44 mt-2 whitespace-normal break-words theme-text-muted">{s.error}</p>}</td>
                <td className="px-4 tabular-nums">{ready ? s.segment_count : "—"}</td>
                <td className="px-4"><div className="text-xs">{new Date(s.created_at).toLocaleString("zh-CN", { dateStyle: "short", timeStyle: "short" })}</div>
                  <div className="theme-text-muted text-xs mt-1">{s.creator_name}</div></td>
                <td className="px-4">{ready && <div className="w-40 mb-2"><RemixActions source={s.id} quick={quick} /></div>}{ready ?
                  <button className="theme-text-accent" onClick={() => setPreview(s)}>预览</button> :
                  s.status === "failed" && allowImport ? <button className="theme-text-accent" onClick={() => retry(s.id)}>重新分析</button> : "—"}</td>
              </tr>;
            })}</tbody>
          </table>
        </div>}
      {pages > 1 && <div className="flex items-center justify-end gap-4 px-4 py-3 text-xs">
        <button className={action} disabled={filter.page === 1} aria-label="上一页" onClick={() => update({ page: filter.page - 1 })}><ChevronLeft size={14} /></button>
        {filter.page} / {pages}
        <button className={action} disabled={filter.page >= pages} aria-label="下一页" onClick={() => update({ page: filter.page + 1 })}><ChevronRight size={14} /></button>
      </div>}
    </section>
    {files && <SourceImport tree={tree} initialFiles={files} selectedBrand={filter.brand} selectedSpu={filter.spu}
      memoryKey={"clip-lab:last-spu:" + user?.id} onClose={() => setFiles(null)}
      onSubmit={(brand, spu) => { setFilter({ ...reset, brand, spu }); setFiles(null); }} />}
    {preview && <Modal title={preview.original_name} subtitle={preview.spu_name + " · " + preview.width + " × " + preview.height + " · " + preview.frame_count + " 帧"}
      open onClose={() => setPreview(null)}>{preview.status === "ready" && <Media id={preview.id} player />}
      <div className="mt-4 flex gap-3 justify-end">
        {deletion.single(preview, preview.original_name)}
        {preview.status === "ready" && <div className="w-40"><RemixActions source={preview.id} quick={quick} /></div>}
      </div>
    </Modal>}
  </div>;
}
