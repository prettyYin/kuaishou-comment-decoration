import { useRef, useState } from "react";
import { ChevronDown, FileVideo2, FolderOpen, FolderUp, UploadCloud, X } from "lucide-react";
import { Modal } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { useClipUploads } from "@/components/ClipUploadQueue";
import type { BrandTreeItem } from "@/types/api";

export function formatBytes(bytes: number) {
  if (bytes < 1024 ** 2) return Math.ceil(bytes / 1024) + " KB";
  if (bytes < 1024 ** 3) return (bytes / 1024 ** 2).toFixed(1) + " MB";
  return (bytes / 1024 ** 3).toFixed(2) + " GB";
}

function problem(file: File) {
  if (!file.size) return "空文件";
  if (!file.type.startsWith("video/") && !/\.(mp4|mov|m4v|mkv|webm|avi|flv|ts|mts|m2ts|mpeg|mpg|wmv|mxf|ogv|3gp)$/i.test(file.name)) {
    return "请选择视频文件";
  }
  return "";
}

const captions = {
  pending: "待上传", running: "上传中", done: "已导入", duplicate: "已复用已有视频",
  error: "上传失败", cancelled: "已取消",
};

export function ImportProgress({ onFilter, material = false }: { onFilter: (batchId: string) => void; material?: boolean }) {
  const { batch, busy, dismiss, retry, cancel } = useClipUploads();
  const [expanded, setExpanded] = useState<boolean>();
  if (!batch || (batch.destination === "material") !== material) return null;
  const resolved = batch.items.filter(item => item.state === "done" || item.state === "duplicate");
  const errors = batch.items.filter(item => item.state === "error").length;
  const percent = batch.items.reduce((sum, item) => sum + item.percent, 0) / batch.items.length;
  const visible = expanded ?? errors > 0;
  return <section className="glass-panel rounded-2xl overflow-hidden">
    <div className="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
      <button className="flex gap-2 items-center" aria-expanded={visible} onClick={() => setExpanded(!visible)}>
        <FolderUp size={17} className="theme-text-accent" />
        {batch.product} · {busy ? "上传中" : material ? "上传结束" : "导入结束"}
        <span className="theme-text-muted tabular-nums">{resolved.length} / {batch.items.length} 条</span>
        {errors > 0 && <span className="text-[var(--badge-rose-text)]">{errors} 条失败</span>}
        <ChevronDown size={15} className={visible ? "rotate-180" : ""} />
      </button>
      <button className="ml-auto text-xs theme-text-accent" onClick={() => onFilter(batch.id)}>
        {material ? "查看进度与校对" : "查看本批"}
      </button>
      {!busy && <button className="theme-text-muted" aria-label="关闭批次明细" onClick={dismiss}><X size={16} /></button>}
    </div>
    {busy && <div className="h-1 bg-[var(--surface-alt)]"><div className="h-full bg-[var(--accent-1)] transition-all" style={{ width: percent + "%" }} /></div>}
    {visible && <div className="max-h-48 overflow-auto px-4 pb-2">{batch.items.map((item, i) =>
      <div key={i} className="flex gap-3 py-2 text-xs items-center border-t border-[var(--border-subtle)]">
        <span className="truncate flex-1" title={item.file.name}>{item.file.name}</span>
        <span className="theme-text-muted max-w-[50%] break-words">
          {item.state === "error" ? item.error : captions[item.state]}
          {item.state === "running" && " " + item.percent + "%"}
        </span>
        {item.state === "error" && <button className="theme-text-accent" onClick={() => retry(i)}>续传</button>}
        {item.state === "pending" && <button onClick={() => cancel(i)}>取消</button>}
      </div>)}</div>}
  </section>;
}

interface ImportProps {
  material?: boolean;
  tree: BrandTreeItem[];
  selectedBrand: number | null;
  selectedSpu: number | null;
  memoryKey: string;
  initialFiles: File[];
  onClose: () => void;
  onSubmit: (brand: number, spu: number) => void;
}

export function SourceImport({ tree, selectedBrand, selectedSpu, memoryKey, initialFiles, onClose, onSubmit, material = false }: ImportProps) {
  const { submit, busy } = useClipUploads();
  const { showToast } = useToast();
  const picker = useRef<HTMLInputElement>(null);
  const products = tree.flatMap(brand => brand.spus.map(spu => ({ brand, spu })));
  const choices = products.filter(p => !selectedBrand || selectedBrand === p.brand.id);
  const preferred = choices.find(p => p.spu.id === (selectedSpu || Number(localStorage.getItem(memoryKey))))
    ?? (choices.length === 1 ? choices[0] : undefined);
  const [productId, setProductId] = useState(preferred?.spu.id || 0);
  const product = products.find(p => p.spu.id === productId);
  const [files, setFiles] = useState<File[]>(initialFiles);
  const [dragging, setDragging] = useState(false);

  function append(list: FileList | null) {
    const incoming = Array.from(list ?? []);
    if (incoming.length) setFiles(prev => [...prev, ...incoming]);
  }
  function send() {
    if (!files.length || !product || busy) return;
    if (files.some(problem)) {
      showToast("请先移除列表中标记的无效文件", "warning");
      return;
    }
    const { brand, spu } = product;
    submit(files, brand.id, spu.id, spu.name, material ? "material" : "benchmark");
    localStorage.setItem(memoryKey, String(spu.id));
    onSubmit(brand.id, spu.id);
  }
  return <Modal open onClose={onClose} title={material ? "导入原料视频" : "导入对标视频"}>
    {material ? <fieldset className="min-w-0">
      <legend className="text-sm font-medium">选择商品</legend>
      <div className="mt-2 max-h-60 overflow-y-auto rounded-xl border border-[var(--border-subtle)] divide-y divide-[var(--border-subtle)]">
        {tree.map(brand => <div key={brand.id} role="group" aria-label={brand.name} className="px-3.5 py-2.5">
          <div className="flex items-center gap-2 text-sm">
            <FolderOpen size={16} className="shrink-0 theme-text-muted" />
            <span className="font-medium break-all">{brand.name}</span>
            {!brand.spus.length && <span className="text-xs theme-text-muted ml-auto shrink-0">暂无商品</span>}
          </div>
          {!!brand.spus.length && <div className="mt-2 ml-2 border-l border-[var(--border-strong)] pl-3 flex flex-wrap gap-2">
            {brand.spus.map(spu => <label key={spu.id} className={"flex items-center gap-2 px-3 py-1.5 rounded-lg cursor-pointer text-sm border " +
              "focus-within:ring-2 focus-within:ring-[var(--accent-1)] " + (productId === spu.id
                ? "border-[var(--accent-1)] bg-[var(--accent-1)]/10 theme-text-accent"
                : "border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]")}>
              <input type="radio" name="material-product" className="shrink-0 accent-[var(--accent-1)]"
                value={spu.id} checked={productId === spu.id} onChange={() => setProductId(spu.id)} />
              <span className="break-all">{spu.name}</span>
            </label>)}
          </div>}
        </div>)}
        {!products.length && <p className="text-sm theme-text-muted p-3">暂无可用商品，请在品牌管理中添加商品。</p>}
      </div>
    </fieldset> : <label className="block text-sm font-medium">品牌与商品
      <select className="theme-select w-full mt-2 px-3 py-2.5 rounded-xl" value={productId} onChange={e => setProductId(Number(e.target.value))}>
        <option value={0}>{products.length ? "请选择商品" : "暂无可用商品，请在品牌管理中添加商品"}</option>
        {products.map(({ brand, spu }) => <option key={spu.id} value={spu.id}>{brand.name}　/　{spu.name}</option>)}
      </select>
    </label>}
    <input ref={picker} type="file" multiple hidden accept="video/*,.mkv,.mov,.m4v,.webm" onChange={e => {
      append(e.target.files);
      e.target.value = "";
    }} />
    <button type="button" onClick={() => picker.current?.click()}
      onDragOver={e => { e.preventDefault(); setDragging(true); }}
      onDragLeave={() => setDragging(false)}
      onDrop={e => { e.preventDefault(); setDragging(false); append(e.dataTransfer.files); }}
      className={"flex w-full flex-col items-center justify-center gap-2 mt-5 mb-4 p-6 rounded-xl border border-dashed hover:bg-[var(--surface-hover)] " +
        (dragging ? "border-[var(--accent-1)] bg-[var(--surface-hover)]" : "border-[var(--border-strong)]")}>
      <UploadCloud size={25} className="theme-text-accent" />
      <span className="text-sm">拖放视频到这里，或<span className="theme-text-accent">选择本机文件</span></span>
      <span className="text-xs theme-text-muted">{material ? "可多选 · 自动切割和入库，可在入库记录中校对" : "可多选 · 分析完成后即可一键生成"}</span>
    </button>
    {files.length > 0 && <>
      <div className="flex justify-between text-xs theme-text-muted mb-1">
        <span>已选 {files.length} 条 · {formatBytes(files.reduce((sum, f) => sum + f.size, 0))}</span>
        <button onClick={() => setFiles([])}>清空</button>
      </div>
      <div className="max-h-44 overflow-auto">
        {files.map((file, i) => <div className="flex gap-2 py-2 text-sm items-center" key={i}>
          <FileVideo2 size={16} className="theme-text-muted" />
          <span className="flex-1 truncate" title={file.name}>{file.name}</span>
          {problem(file) ? <span className="text-xs text-[var(--badge-rose-text)]">{problem(file)}</span>
            : <span className="text-xs theme-text-muted">{formatBytes(file.size)}</span>}
          <button aria-label={"移除 " + file.name} onClick={() => setFiles(files.filter((_, k) => k !== i))}><X size={15} /></button>
        </div>)}
      </div>
    </>}
    <div className="flex gap-2 justify-end pt-4 text-sm">
      <button className="theme-btn-secondary px-4 py-2 rounded-xl" onClick={onClose}>取消</button>
      <button disabled={busy || !product || !files.length} className="theme-btn-primary disabled:opacity-40 px-4 py-2 rounded-xl" onClick={send}>
        确认导入{files.length > 0 ? " " + files.length + " 条" : ""}
      </button>
    </div>
  </Modal>;
}
