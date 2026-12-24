import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ArrowRight, Clapperboard, FileText, Film, FolderOpen, LoaderCircle, SlidersHorizontal, Upload, Video } from "lucide-react";
import { Modal } from "@/components/Modal";
import { useConfirm } from "@/components/ConfirmDialog";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { studio, type Output } from "@/lib/clipStudio";
import { time, type MediaSource } from "@/lib/precheck";
import type { Rule } from "@/lib/precheckRules";
import { RuleDialog, ScriptCheck } from "@/components/precheck/ScriptCheck";
import { VideoReview } from "@/components/precheck/VideoReview";
import "@/components/precheck/precheck.css";

function fromOutput(o: Output): MediaSource {
  return { id: o.id, name: o.filename || o.name, product: o.brand+" · "+o.product, scope:[o.brand_id,o.spu_id] };
}

function OutputPicker({close, choose}: {close: () => void; choose: (o: Output) => void}) {
  const [items,setItems] = useState<Output[]>();
  const [query,setQuery] = useState("");
  const [error,setError] = useState("");
  useEffect(() => {
    let live = true;
    studio.outputs({mine:false}).then(r => { if (live) setItems(r.items.filter(o => o.status==="ready")); })
      .catch(e => { if (live) setError(e.message); });
    return () => {live=false;};
  }, []);
  const filtered = items?.filter(o => [o.name,o.filename,o.product,o.brand,"#"+o.id].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  return <Modal open title="选择裂变成片" onClose={close}>
    <input type="search" className="theme-input w-full text-sm px-3 h-10 rounded-xl" placeholder="搜索成片名称、编号、品牌或商品"
      value={query} onChange={e => setQuery(e.target.value)}/>
    <div className="mt-4 space-y-2">
      {error || (!items && "正在读取成片…")}
      {filtered?.length===0 && <p className="text-sm theme-text-muted">{query ? "没有匹配的成片" : "还没有生成成功的裂变成片"}</p>}
      {filtered?.map(o => <button key={o.id} onClick={() => choose(o)}
        className="theme-btn-secondary rounded-xl p-3 flex items-center gap-3 w-full text-left">
        <Film size={20} className="shrink-0 theme-text-accent" />
        <span className="min-w-0 mr-auto text-sm"><span className="block truncate">{o.filename || o.name}</span>
          <span className="theme-text-muted text-xs">#{o.id} · {o.brand} · {o.product} · {time(o.seconds)}</span></span>
        <ArrowRight size={15} className="shrink-0"/>
      </button>)}
    </div>
  </Modal>;
}

export function PrecheckPage() {
  const [params, setParams] = useSearchParams();
  const id = params.get("output");
  const {user,can} = useAuth();
  const {showToast} = useToast();
  const confirm = useConfirm();
  const [script,setScript] = useState(false);
  const [dialog,setDialog] = useState<"picker"|"rules">();
  const [source,setSource] = useState<MediaSource>();
  const picked = useRef<MediaSource | undefined>(undefined);
  const [error,setError] = useState("");
  const [drag,setDrag] = useState(false);
  const [revision,setRevision] = useState(0);
  const local = useRef<HTMLInputElement>(null);
  const dirty = useRef(false);
  const canExport = can(PERMS.CLIP_LAB_EXPORT);
  const canUpload = canExport || can(PERMS.CLIP_LAB_IMPORT);
  const scope = source?.product || "本地视频与文案";
  const key = "hongmai.precheck.rules.v1:" + JSON.stringify([user?.id, source?.scope ?? "local"]);
  const rules: Rule[] = useMemo(() => {
    try {
      const stored = JSON.parse(localStorage.getItem(key) || "[]");
      return Array.isArray(stored) ? stored.filter(r => typeof r?.word === "string" && typeof r.replacement === "string") : [];
    } catch {return [];}
  }, [key,revision]);

  useEffect(() => {
    if (!id) return;
    if (picked.current && String(picked.current.id) === id) {
      setSource(picked.current);
      picked.current = undefined;
      return;
    }
    let live = true;
    setSource(undefined);
    setError("");
    studio.outputs({job_id:Number(id),mine:false}).then(r => {
      const item = r.items.find(o => String(o.id)===id && o.status==="ready");
      if (!item) throw Error("成片不存在、尚未完成或无权访问");
      if (live) setSource(fromOutput(item));
    }).catch(e => { if (live) setError(e.message); });
    return () => {live=false;};
  }, [id]);

  async function choose(input: Output | File) {
    if (input instanceof File && (!/\.mp4$/i.test(input.name) || !input.size || input.size>512*1024*1024)) {
      showToast("请选择不超过 512 MB 的 MP4 文件","error"); return;
    }
    if (dirty.current && !await confirm({title:"切换视频",message:"切换后当前修改和修复版将清除，请先下载需要保留的文件。",confirmText:"切换"})) return;
    dirty.current = false;
    setError(""); setDialog(undefined);
    if (input instanceof File) {
      setParams({}, {replace:true});
      setSource({name:input.name,file:input});
    } else {
      if (String(input.id) === id) {
        setSource(fromOutput(input));
        return;
      }
      picked.current = fromOutput(input);
      setParams({output:String(input.id)}, {replace:true});
    }
  }
  const picker = <button aria-label="选择成片" title="选择成片" className="theme-btn-secondary pc-btn" onClick={() => setDialog("picker")}><FolderOpen size={16}/><span>选择成片</span></button>;
  const upload = canUpload && <button aria-label="导入视频" title="导入视频" className="theme-btn-primary pc-btn" onClick={() => local.current?.click()}><Upload size={16}/><span>导入视频</span></button>;
  return <div className="precheck">
    <div className="pc-head flex gap-3 flex-wrap items-center mb-5">
      <h1 className="text-xl sm:text-2xl font-bold mr-auto">预审修复</h1>
      <button aria-label="预审规则" title="预审规则" className="pc-btn theme-btn-secondary" onClick={() => setDialog("rules")}><SlidersHorizontal size={16}/><span>预审规则</span></button>
      {!script && source && <>{picker}{upload}</>}
    </div>
    <div className="mb-5 flex items-center gap-3 flex-wrap">
      <div className="glass-panel pc-tabs">
        <button aria-pressed={!script} onClick={() => setScript(false)}><Video size={16}/>视频预审</button>
        <button aria-pressed={script} onClick={() => setScript(true)}><FileText size={16}/>文案预审</button>
      </div>
      {!script && source && <div className="flex gap-2 items-center min-w-0 flex-1 basis-48 justify-end text-sm theme-text-muted">
        {source.id && <Link className="shrink-0 hover:underline" to="/clip-lab/outputs"><Clapperboard size={15} className="inline mr-1"/>成片 #{source.id}</Link>}
        <span className="truncate" title={source.name}>{source.name}</span>
      </div>}
    </div>
    <input hidden type="file" accept=".mp4,video/mp4" ref={local} onChange={e => {
      const f=e.target.files?.[0]; if(f) void choose(f); e.target.value="";
    }}/>
    <div hidden={script}>
      {error && <p role="alert" className="badge-rose rounded-xl text-sm p-3 mb-4">{error}</p>}
      {source ? <VideoReview key={source.id ?? source.name + source.file?.lastModified} source={source} canExport={canExport}
        rules={rules} dirty={dirty}/> : id && !error ? <LoaderCircle className="animate-spin mx-auto mt-20"/> :
        <section className="glass-panel rounded-2xl p-4 sm:p-7">
          <div className={"pc-drop " + (drag ? "is-dragging" : "")} onDragOver={e => { e.preventDefault(); setDrag(canUpload); }}
            onDragLeave={() => setDrag(false)} onDrop={e => {
              e.preventDefault(); setDrag(false); const f = e.dataTransfer.files[0]; if (canUpload && f) void choose(f);
            }}>
            <div className="pc-icon"><Clapperboard size={32}/></div>
            <h2 className="!text-lg">选择要预审的视频</h2>
            <p className="text-sm theme-text-muted">识别口播与画面文字，定位风险片段，逐句确认后导出修复版。</p>
            <div className="flex gap-3 flex-wrap justify-center my-2">{picker}{upload}</div>
            {canUpload && <p className="text-xs theme-text-muted">或拖入 MP4 文件，最大 512 MB · 原片保持不变</p>}
          </div>
        </section>}
    </div>
    <div hidden={!script}><ScriptCheck rules={rules}/></div>
    {dialog==="picker" && <OutputPicker close={() => setDialog(undefined)} choose={choose}/>}
    {dialog==="rules" && <RuleDialog rules={rules} close={() => setDialog(undefined)} scope={scope} update={items => {
      try { localStorage.setItem(key, JSON.stringify(items)); setRevision(n => n+1); }
      catch { showToast("无法保存到本机浏览器","error"); }
    }}/>}
  </div>;
}
