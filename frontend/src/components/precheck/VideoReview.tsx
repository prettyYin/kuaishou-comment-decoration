import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { CheckCircle2, CircleAlert, Captions, Download, FileDown, Film, LoaderCircle, Play, RefreshCw, ScanLine, Search, WandSparkles } from "lucide-react";
import { useToast } from "@/components/Toast";
import { useConfirm } from "@/components/ConfirmDialog";
import { remix } from "@/lib/clipRemix";
import { actions, analyze, download, repair, report, review, time, type Analysis, type Edit, type MediaSource, type Row } from "@/lib/precheck";
import { parseSrt, type Cue, type Rule } from "@/lib/precheckRules";
import { EditPanel, RowSummary } from "./EditPanel";
import { ReviewPlayer } from "./ReviewPlayer";

type Filter = "pending" | "all" | "done";
type Version = {blob: File; check?: Analysis};

export function VideoReview({source, rules, canExport, dirty}: {
  source: MediaSource; rules: Rule[]; canExport: boolean; dirty: RefObject<boolean>;
}) {
  const {showToast} = useToast();
  const confirm = useConfirm();
  const [original,setOriginal] = useState<Blob>();
  const [analysis,setAnalysis] = useState<Analysis>();
  const [srt,setSrt] = useState<Cue[]>([]);
  const [output,setOutput] = useState<Version>();
  const [after,setAfter] = useState(false);
  const [busy,setBusy] = useState("正在识别口播和画面文字");
  const [error,setError] = useState("");
  const [retry,setRetry] = useState(0);
  const [saved,setSaved] = useState<Record<number,Edit>>({});
  const [filter,setFilter] = useState<Filter>("pending");
  const [query,setQuery] = useState("");
  const [active,setActive] = useState<number>();
  const [compare,setCompare] = useState<number>();
  const [expanded,setExpanded] = useState(true);
  const video = useRef<HTMLVideoElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const controller = useRef<AbortController>(null);
  const list = useRef<HTMLDivElement>(null);
  const stem = source.name.replace(/\.mp4$/i,"");
  const rows = useMemo(() => review(analysis?.lines ?? [],srt,rules), [analysis,srt,rules]);
  const repairs = Object.values(saved).filter(e => e.action !== "keep");
  const flagged = rows.filter(r => r.hits.length);
  const pending = flagged.filter(r => !saved[r.id]);
  const done = rows.filter(r => saved[r.id]);
  const high = pending.filter(r => r.hits.some(h => h.level==="high")).length;
  const rechecked = useMemo(() => review(output?.check?.lines ?? [],[],rules).filter(r => r.hits.length),[output,rules]);
  const info = after ? output?.check : analysis;
  const blob = after ? output?.blob : original;
  const view = after ? rechecked : filter==="pending" ? pending : filter==="done" ? done : rows;
  const filtered = query ? view.filter(r => r.text.toLowerCase().includes(query.toLowerCase())) : view;
  const selected = filtered.find(r => r.id === active) ?? filtered[0];
  const comparisons = done.flatMap(r => {
    const edit = saved[r.id];
    if (edit.action === "keep") return [];
    const shift = repairs.reduce((s,c) => c.action === "cut" && c.end <= edit.start ? s+c.end-c.start : s,0);
    const start = edit.start - shift, end = edit.end - shift;
    const match = output?.check?.lines.some(l => l.source===r.source && l.start<end && l.end>start
      && l.text.replace(/\s/g,"") === edit.text.replace(/\s/g,""));
    return [{r,edit,start,end,match}];
  });
  const clip = after ? comparisons.find(c => c.r.id===compare) : undefined;

  useEffect(() => {
    const ctrl = new AbortController();
    controller.current = ctrl;
    const {signal} = ctrl;
    dirty.current = false;
    setBusy("正在识别口播和画面文字");
    setError("");
    setAnalysis(undefined); setSaved({}); setOutput(undefined); setSrt([]); setAfter(false);
    setOriginal(source.file);
    if (source.id) remix.preview(source.id,signal).then(data => {if (!signal.aborted) setOriginal(data);})
      .catch(e => {if (!signal.aborted) setError(e.message);});
    analyze(source,signal).then(result => {
      if (signal.aborted) return;
      setAnalysis(result);
      setFilter(review(result.lines,[],rules).some(r=>r.hits.length) ? "pending" : "all");
    }).catch(e => {if (!signal.aborted) setError(e.message);})
      .finally(() => {if (!signal.aborted) setBusy("");});
    return () => ctrl.abort();
  }, [source,retry,dirty]);

  function switchTab(next: Filter) {
    setFilter(next); setActive(undefined); setQuery(""); setExpanded(true);
    list.current?.scrollTo(0,0);
  }
  function select(r: Row, marker = false) {
    setCompare(undefined);
    if (marker) {
      setQuery("");
      if (!after) setFilter(saved[r.id] ? "done" : "pending");
      requestAnimationFrame(() => document.getElementById("pc-row-"+r.id)?.scrollIntoView({block:"nearest"}));
    }
    const v = video.current;
    if (v) {v.pause(); v.currentTime = r.start + Math.min(.12,(r.end-r.start)/2);}
    setExpanded(marker || selected?.id!==r.id || !expanded);
    setActive(r.id);
  }
  async function store(row: Row, edit?: Edit) {
    if (edit && edit.action !== "keep") {
      const track = (e: Edit) => e.action==="mute" || e.action==="voice" ? "audio" : "picture";
      const overlap = done.find(r => {
        const prior = saved[r.id];
        return row.id !== r.id && prior.action !== "keep" && prior.start < edit.end && edit.start < prior.end &&
          (prior.action==="cut" || edit.action==="cut" || track(prior)===track(edit));
      });
      if (overlap) {
        showToast("与已确认的 " + time(saved[overlap.id].start) + " 片段重叠，请调整时间或先撤销该项","warning");
        return;
      }
    }
    if (output && !await confirm({title:"更新修复清单",message:"修改后需要重新生成修复版，请先下载需要保留的版本。",confirmText:"继续修改"})) return;
    const next = {...saved};
    if (edit) next[row.id]=edit; else delete next[row.id];
    setOutput(undefined); setSaved(next); setError(""); setActive(undefined); setExpanded(true);
    dirty.current = Object.keys(next).length>0;
    if (filter==="pending" && pending.length===1 && edit) switchTab("done");
    if (filter==="done" && done.length===1 && !edit) switchTab("pending");
    showToast(edit ? "已加入确认清单" : "已撤销","success");
  }
  async function run(operation: "render" | "recheck") {
    const signal = controller.current!.signal;
    setBusy(operation === "render" ? "正在生成修复版" : "正在重新识别修复版");
    setError("");
    try {
      if (operation === "render") {
        const result = await repair(source, repairs, signal);
        if (signal.aborted) return;
        setOutput({blob:new File([result], stem+"_修复版.mp4",{type:"video/mp4"})});
        setAfter(true);
      } else if (output) {
        const check = await analyze({name:output.blob.name,file:output.blob}, signal);
        if (signal.aborted) return;
        setOutput({...output,check});
      }
      setActive(undefined); setCompare(undefined); setQuery(""); setExpanded(true);
    } catch(e) { if (!signal.aborted) setError(e instanceof Error ? e.message : "处理失败，请重试"); }
    finally { if (!signal.aborted) setBusy(""); }
  }
  async function importSrt(file: File) {
    if (!analysis || file.size>512*1024) return showToast("请选择 512 KB 以内的 SRT 字幕","error");
    try {
      const cues = parseSrt(await file.text(),analysis.duration);
      if (dirty.current && !await confirm({title:"导入同版字幕",message:"导入会重排时间线并清空当前修改与修复版。",confirmText:"继续导入"})) return;
      setSrt(cues); setSaved({}); setOutput(undefined); dirty.current=false;
      switchTab(review(analysis.lines,cues,rules).some(r=>r.hits.length) ? "pending" : "all");
      showToast("已导入 "+cues.length+" 条字幕","success");
    } catch(e) {showToast(e instanceof Error ? e.message : "导入失败","error");}
  }
  function exportReport() {
    report({name:source.name, outputId:source.id, product:source.product,
      analysis, rules, rows:rows.map(r => ({...r,confirmed:saved[r.id]})), pending:pending.length,
      repaired:output?.blob.name, recheck:output?.check, remaining:output?.check ? rechecked : undefined,
      comparisons: output?.check ? comparisons.map(({r,edit,start,end,match}) => ({
        id:r.id,start,end,matched:edit.action==="caption" || edit.action==="voice" ? match : undefined,
      })) : undefined},stem);
  }
  return <>
    {error && <div role="alert" className="badge-rose mb-4 p-3 text-sm rounded-xl">{error}
      {!analysis && !busy && <button className="ml-3 underline" onClick={()=>setRetry(n=>n+1)}>重试</button>}</div>}
    {info?.warnings.map(w => <div key={w} className="badge-amber mb-3 text-sm rounded-xl p-3">{w}</div>)}
    <div className="pc-work">
      <section className="glass-panel pc-player">
        <div className="pc-toolbar">
          <h2 className="flex items-center gap-2"><Film size={17}/>视频预览</h2>
          {output ? <div className="pc-switch">
            <button aria-pressed={!after} onClick={()=>{setAfter(false);switchTab("done");setActive(compare);}}>原片</button>
            <button aria-pressed={after} onClick={()=>{setAfter(true);setCompare(selected?.id);setActive(undefined);setQuery("");}}>修复版</button>
          </div> : <span className="theme-text-muted text-xs">{analysis && analysis.width+" × "+analysis.height}</span>}
        </div>
        {blob ? <ReviewPlayer video={video} blob={blob} markers={after ? rechecked : flagged} selected={clip ?? selected} onSelect={r => select(r,true)}/>
          : <div className="pc-stage"><Film className="theme-text-muted" size={36}/></div>}
        <div className="pc-player-foot">
          {after && output ? <button className="pc-btn theme-btn-secondary w-full" onClick={() => download(output.blob,output.blob.name)}>
            <Download size={15}/>下载修复版 MP4</button> :
            <><span className="text-xs theme-text-muted">{analysis && (analysis.audio ? "含音轨" : "无音轨")}{analysis?.interval && " · 每 "+analysis.interval.toFixed(1)+" 秒抽帧"}</span>
            <button className="text-xs inline-flex items-center gap-1 hover:underline" onClick={()=>input.current?.click()} disabled={!!busy || !analysis}>
              <Captions size={16}/>{srt.length ? "更换 SRT" : "导入 SRT"}</button>
            <input hidden type="file" accept=".srt" ref={input} onChange={e => {
              const f=e.target.files?.[0]; if(f) void importSrt(f); e.target.value="";
            }}/></>}
        </div>
      </section>
      <section className="glass-panel pc-results">
        <div className="pc-toolbar">
          <h2 className="flex items-center gap-2"><ScanLine size={18}/>{after ? "成片复检" : "风险定位"}</h2>
          <button className="inline-flex text-xs theme-text-muted items-center gap-1 hover:underline" disabled={!analysis} onClick={exportReport}>
            <FileDown size={15}/>导出报告</button>
        </div>
        {busy || !analysis ? <div className="pc-message" role="status">
          {busy && <LoaderCircle className="animate-spin theme-text-accent" size={28}/>}{busy || "等待重新识别"}
        </div> : <>
          {!after && <div className="pc-controls">
            <div className="pc-switch">
              {([["pending","待处理",pending.length], ["all","全部片段",rows.length], ["done","已确认",done.length]] as const).map(([k,label,count]) =>
                <button key={k} aria-pressed={filter===k} onClick={() => switchTab(k)}>{label} {count}</button>)}
            </div>
            <label className="relative grow min-w-28">
              <Search size={14} className="theme-text-muted absolute left-2.5 top-2.5"/>
              <input type="search" className="theme-input !pl-8 w-full" aria-label="搜索片段" placeholder="搜索片段"
                value={query} onChange={e=>{setQuery(e.target.value);setExpanded(true);}}/>
            </label>
          </div>}
          {after && !output?.check ? <div className="pc-message">
            <CheckCircle2 size={38} className="text-[var(--tone-emerald-text)]"/>
            <h2>修复版已生成</h2>
            <p className="text-sm theme-text-muted">已应用 {repairs.length} 处修改。可以切换原片对照，或重新检测修复版。</p>
            <button className="pc-btn theme-btn-primary" onClick={()=>run("recheck")}><RefreshCw size={15}/>开始复检</button>
          </div> : <div className="pc-list" ref={list}>
            {after && output?.check && <div className="space-y-3 mb-4">
              <div className={"flex items-center gap-3 p-4 rounded-xl " + (rechecked.length || info?.warnings.length ? "badge-amber" : "badge-emerald")}>
                {rechecked.length || info?.warnings.length ? <CircleAlert size={23}/> : <CheckCircle2 size={23}/>}
                <div>
                  <h2>{info?.warnings.length ? "部分内容需要人工复核" : rechecked.length ? "仍有 "+rechecked.length+" 个风险片段" : "复检未命中风险词"}</h2>
                  <p className="text-xs mt-1">原片命中 {flagged.length} 个片段，已修改 {repairs.length} 处。抽帧和转写可能遗漏，请人工回看。</p>
                </div>
              </div>
              <h3 className="text-sm font-semibold pt-2">修改前后对照</h3>
              {comparisons.map(({r,edit,start,end,match}) => {
                const checkText = edit.action==="caption" || edit.action==="voice";
                return <button key={r.id} type="button" className={"pc-compare " + (compare===r.id?"is-selected":"")} onClick={() => {
                  setCompare(r.id);
                  if (video.current) { video.current.pause(); video.current.currentTime = start + Math.min(.12,(end-start)/2); }
                }}>
                  <span className="pc-stamp"><Play size={11} fill="currentColor"/>{time(start)}</span>
                  <span className="space-y-1 break-all">
                    <span className="block text-xs theme-text-muted line-through">{r.text}</span>
                    <span className="block text-sm">{checkText ? edit.text : actions[edit.action]}</span>
                  </span>
                  <span className={"pc-tag ml-auto "+(match && checkText?"badge-emerald":"badge-amber")}>
                    {match && checkText ? edit.action==="voice" ? "口播已匹配" : "字幕已匹配" : "需人工核对"}</span>
                </button>;
              })}
              {!!rechecked.length && <h3 className="text-sm font-semibold pt-2">复检命中片段</h3>}
            </div>}
            {!after && !filtered.length && <div className="pc-message">
              {info?.warnings.length ? <CircleAlert size={28} className="text-[var(--tone-amber-text)]"/> : <CheckCircle2 size={28}/>}
              {query ? "没有匹配的片段" :
                filter==="done" ? "尚未确认任何片段" : filter==="all" ? "未识别到口播或画面文字" : "暂无待处理的风险片段"}
              <span className="text-xs theme-text-muted">抽帧和语音识别可能有遗漏，发布前请人工复核。</span>
            </div>}
            {filtered.map(r => {
              const open = selected?.id === r.id && expanded;
              return <article className={"pc-row "+(open ? "is-open" : "")} key={r.id} id={"pc-row-"+r.id}>
                <RowSummary row={r} onClick={()=>select(r)} status={!after && saved[r.id] ? actions[saved[r.id].action] : undefined}/>
                {open && !after && <EditPanel key={r.id+":"+JSON.stringify(saved[r.id])} row={r} saved={saved[r.id]} rules={rules}
                  duration={analysis.duration} disabled={!!busy} save={edit => store(r,edit)}/>}
              </article>;
            })}
          </div>}
          <div className="pc-footer">
            {after ? <>
              <span className="text-xs theme-text-muted">{output?.check ? "复检命中 "+rechecked.length+" 个片段" : "等待复检"}</span>
              <button className="pc-btn theme-btn-secondary" onClick={()=>{setAfter(false);switchTab("done");}}>返回修改</button>
            </> : <>
              <div className="flex gap-3 items-center text-xs">
                <span className="pc-dot text-[var(--tone-rose-text)]">高风险 {high}</span>
                <span className="pc-dot text-[var(--tone-amber-text)]">中风险 {pending.length-high}</span>
              </div>
              {canExport ? <button disabled={!repairs.length} className="pc-btn theme-btn-primary" onClick={()=>run("render")}>
                <WandSparkles size={16}/>生成修复版{repairs.length ? " ("+repairs.length+")" : ""}</button>
                : <span className="text-xs theme-text-muted">生成视频需剪辑导出权限</span>}
            </>}
          </div>
        </>}
      </section>
    </div>
  </>;
}
