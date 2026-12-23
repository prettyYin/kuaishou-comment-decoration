import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ArrowLeft, ArrowRight, Check, Download, LoaderCircle, Play, RefreshCw, Replace } from "lucide-react";
import { shotLabel } from "@/components/clip-lab/LibraryPlayer";
import { clock, RemixPlayer } from "@/components/clip-lab/RemixPlayer";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { remix, type Plan, type Position, type RemixJob } from "@/lib/clipRemix";

const secondary = "theme-btn-secondary inline-flex items-center justify-center gap-2 px-3 h-9 rounded-xl text-sm disabled:opacity-50";
const primary = "theme-btn-primary inline-flex items-center justify-center gap-2 px-4 h-10 rounded-xl font-medium text-sm disabled:opacity-50";
const duration = (ms: number) => (ms / 1000).toFixed(2) + " 秒";
const path = (source: number) => "/clip-lab/remix/" + source;

export function ClipRemixPage() {
  const { sourceId, jobId } = useParams();
  return <Workspace key={sourceId + "/" + jobId} source={Number(sourceId)} id={Number(jobId) || 0} />;
}

function Workspace({ source, id }: { source: number; id: number }) {
  const { can, user } = useAuth();
  const navigate = useNavigate();
  const allowExport = can(PERMS.CLIP_LAB_EXPORT);
  const developer = user?.clip_lab_dev && can(PERMS.CLIP_LAB_ANNOTATE);
  const [trial, setTrial] = useState(false);
  const [recent, setRecent] = useState<number[]>([]);
  const [retry, setRetry] = useState(0);
  const [job, setJob] = useState<RemixJob>();
  const [plan, setPlan] = useState<Plan>();
  const [jump, setJump] = useState<{ row: Position; play?: boolean }>();
  const [selection, setSelection] = useState(new Set<number>());
  const [filter, setFilter] = useState<"all" | "change" | "keep">("all");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const generating = job?.status === "queued" || job?.status === "processing";
  const ready = job?.status === "ready";

  useEffect(() => {
    const ctrl = new AbortController();
    remix.recent(source, ctrl.signal).then(setRecent).catch(() => {});
    return () => ctrl.abort();
  }, [source, id, retry]);

  useEffect(() => {
    const ctrl = new AbortController();
    let timer = 0;
    setError("");
    setActionError("");
    setPlan(undefined);
    setJob(undefined);
    async function load(first: boolean) {
      try {
        const task = id ? await remix.status(id, ctrl.signal) : undefined;
        const data = task?.plan ?? await remix.plan(source, trial, ctrl.signal);
        if (ctrl.signal.aborted) return;
        if (data.source_id !== source) throw new Error("该方案与原片不符");
        if (first) {
          setPlan(data);
          const changes = data.positions.filter(row => row.replacement);
          setSelection(new Set(changes.map(r => r.start_frame)));
          setFilter(changes.length ? "change" : "all");
          setJump({ row: changes[0] ?? data.positions[0] });
        }
        setJob(task);
        if (task?.status === "queued" || task?.status === "processing")
          timer = window.setTimeout(() => load(false), 1800);
      } catch (e) {
        if (!ctrl.signal.aborted) setError(e instanceof Error ? e.message : "无法载入方案");
      }
    }
    load(true);
    return () => { ctrl.abort(); clearTimeout(timer); };
  }, [source, id, trial, retry]);

  async function submit(data: Plan) {
    setBusy(true);
    setActionError("");
    try {
      if (job) {
        await remix.download(job.id);
        if (!data.trial) setJob({ ...job, exported: true });
      } else {
        const created = await remix.create(data, Array.from(selection));
        navigate(path(source) + "/" + created.id);
      }
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "生成失败，请重试");
    } finally { setBusy(false); }
  }

  const count = selection.size;
  const restart = () => id ? navigate(path(source)) : setRetry(n => n + 1);
  const changeMode = () => setTrial(v => !v);
  const rows = plan?.positions.filter(r => filter === "all" || (filter === "change" ? r.replacement : !r.replacement));
  return <div className="space-y-4 theme-text-main">
    <header className="flex flex-wrap items-center gap-3">
      <Link className={secondary} to="/clip-lab/sources"><ArrowLeft size={16} />成片库</Link>
      <div className="min-w-0 flex-1 basis-52">
        <h1 className="text-xl font-bold">{job ? (plan?.trial ? "开发对照" : "替换结果") + " #" + job.id : "自动换画面"}</h1>
        <p className="theme-text-muted text-xs truncate mt-1" title={plan?.original_name}>{plan?.original_name}</p>
      </div>
      {recent.length > 0 && <select className="theme-select text-sm rounded-xl px-2 h-9" value={id}
        aria-label="最近生成" onChange={e => navigate(path(source) + (e.target.value === "0" ? "" : "/" + e.target.value))}>
        <option value={0}>{id ? "重新匹配" : "最近生成"}</option>
        {recent.map(n => <option key={n} value={n}>方案 #{n}</option>)}
      </select>}
      <button className={secondary} disabled={busy} onClick={restart}><RefreshCw size={15} />重新匹配</button>
      {plan && allowExport && (!job || ready) && <button className={primary} disabled={busy || !count || !!error}
        onClick={() => submit(plan)}>
        {busy ? <LoaderCircle className="animate-spin" size={16} /> : job ? <Download size={16} /> : <Replace size={16} />}
        {job ? (plan.trial ? "下载开发对照" : job.exported ? "重新下载成片" : "导出新成片") :
          (busy ? "正在提交" : plan.trial ? "生成开发对照" : "生成对照预览") + (count ? " · " + count + " 处" : "")}
      </button>}
    </header>
    {error ? <div role="alert" className="glass-panel p-10 text-center rounded-2xl">{error}
      <button className="theme-text-accent ml-3" onClick={() => setRetry(n => n+1)}>重试</button></div> :
      !plan || !jump ? <div className="py-16 flex items-center justify-center gap-2 theme-text-muted text-sm">
        <LoaderCircle size={16} className="animate-spin" />正在核对切点、口播和可用画面…</div> :
      <>
        <div className={"rounded-xl px-4 py-3 flex flex-wrap items-center gap-2 text-sm " +
          (plan.trial ? "badge-amber border" : "glass-panel")}>
          <div className="flex-1 basis-64 leading-6">
            {plan.trial ? <>带原字幕的开发对照可能出现文字、姓名角标与口播冲突。仅供核对，不计入裂变引用。</> :
              <>只使用已发布的去字幕原料。保留原片声音和时长，按 0.8～1.2 倍速匹配完整动作。</>}
            {!plan.replaced && <strong className="block">整片未变更。暂无合格候选，可逐位置查看保留原因。</strong>}
          </div>
          {developer && !job && <button className={secondary} disabled={busy} onClick={changeMode}>
            {plan.trial ? "回到正式匹配" : "试配带字幕素材"}</button>}
        </div>
        {actionError && <p role="alert" className="badge-rose border rounded-xl text-sm p-3">{actionError}</p>}
        {generating && <div className="glass-panel rounded-xl p-4 flex items-center gap-3 text-sm">
          <LoaderCircle size={16} className="animate-spin" />
          {job.status === "queued" ? "等待处理" : job.progress < 30 ? "核对来源" : job.progress < 78 ? "合成整片" : "校验画面与原声"}
          <progress className="flex-1 min-w-0 accent-[var(--accent-1)]" max={100} value={job.progress} />
          {job.progress}%
        </div>}
        {job?.status === "failed" && <div role="alert" className="badge-rose rounded-xl border p-3 text-sm">
          生成失败，未登记引用。{job.error}</div>}
        <div className="grid gap-4 items-start xl:grid-cols-[minmax(0,1.08fr)_minmax(0,1fr)]">
          <div className="min-w-0">
            <RemixPlayer plan={plan} ready={ready ? id : undefined} selection={selection}
              jump={jump} choose={row => { setJump({ row }); setFilter("all");
                requestAnimationFrame(() => document.getElementById("position-" + row.start_frame)?.scrollIntoView({ block: "nearest" }));
              }} />
            <div className="text-xs theme-text-muted mt-3 flex justify-between gap-2 flex-wrap">
              <span>{ready ? "已替换" : job?.status === "failed" ? "失败" : "已选"} {count} 处 · 保留 {plan.positions.length - count} 处
                {ready && " · 输出 " + job.frame_count + " 帧"}</span>
              <div className="flex gap-3">
                {user?.clip_lab_dev && <Link className="theme-text-accent" to={"/clip-lab/review/" + source}>查看整段素材</Link>}
                <Link className="theme-text-accent" to="/clip-lab/library">查看原料库</Link>
              </div>
            </div>
          </div>
          <section className="glass-panel rounded-2xl min-w-0 overflow-hidden">
            <div className="flex items-center px-4 flex-wrap gap-3 border-b border-[var(--border-subtle)]">
              {([["all", "全部", plan.positions.length], ["change", job ? "替换" : "可替换", plan.replaced],
                  ["keep", "保留", plan.positions.length - plan.replaced]] as const).map(([key, title, num]) =>
                <button key={key} className={"text-sm py-3.5 border-b-2 " + (filter === key ?
                  "border-current theme-text-accent font-semibold" : "theme-text-muted border-transparent")}
                  onClick={() => setFilter(key)}>{title} {num}</button>)}
              {!job && plan.replaced > 0 && <button className="ml-auto theme-text-accent text-xs" disabled={busy}
                onClick={() => setSelection(new Set(count === plan.replaced ? [] :
                  plan.positions.filter(r => r.replacement).map(r => r.start_frame)))}>
                {count === plan.replaced ? "取消全选" : "全选"}</button>}
            </div>
            <div className="overflow-y-auto max-h-[min(72vh,830px)]">
              {rows?.map(row => {
                const v = row.replacement, selected = selection.has(row.start_frame);
                return <article id={"position-" + row.start_frame} key={row.start_frame}
                  className={"px-4 py-3.5 border-b border-[var(--border-subtle)] text-sm " +
                  (row.start_frame === jump.row.start_frame ? "bg-[var(--surface-hover)]" : "")}>
                  <div className="flex items-center gap-2 flex-wrap">
                    {v && !job && <input type="checkbox" className="size-4 accent-[var(--accent-1)] cursor-pointer"
                      checked={selected} disabled={busy} aria-label={"替换" + shotLabel(row)} onChange={() => {
                        const next = new Set(selection);
                        if (selected) next.delete(row.start_frame); else next.add(row.start_frame);
                        setSelection(next);
                      }} />}
                    <button className="flex gap-2 items-center font-medium hover:text-[var(--accent-1)]"
                      onClick={() => setJump({ row })}>{shotLabel(row)}
                      <span className="text-xs font-normal tabular-nums theme-text-muted">
                        {clock(row.start_ms)} · {duration(row.end_ms - row.start_ms)}</span>
                    </button>
                    <button className="flex items-center gap-1 text-xs theme-text-accent ml-auto py-1" onClick={() => setJump({ row, play: true })}>
                      <Play size={13} />看衔接</button>
                  </div>
                  <p className="mt-1.5 font-medium break-all">{row.name}</p>
                  {row.speech && <p className="text-sm mt-1 leading-6">{row.speech}</p>}
                  {row.requires.length > 0 && <p className="text-xs theme-text-muted mt-1">口播要求 · {row.requires.join("、")}</p>}
                  {v && <div className="mt-2 space-y-1.5 rounded-xl bg-[var(--surface-inset)] p-3 text-xs leading-5">
                    <div className="flex items-center gap-1.5 flex-wrap">
                      <ArrowRight className="theme-text-accent" size={14} />
                      <strong className="text-sm">{shotLabel(v)}{v.segment !== null && " · 片段 " + (v.segment+1)}</strong>
                      <span>{duration(v.duration_ms)} · {Number(v.speed.toFixed(3))}×</span>
                      <span className={"rounded-md px-1.5 " + (v.original ? "badge-amber" : "badge-emerald")}>
                        {v.original ? "带原字幕" : "已去字幕"}</span>
                    </div>
                    <p className="break-all">{v.name} · {v.original_name}</p>
                    <p className="theme-text-muted">取帧 [{v.start_frame}, {v.end_frame}) · {row.reason}</p>
                    {v.original && v.speech && <p className="theme-text-muted">候选口播（不采用） · {v.speech}</p>}
                  </div>}
                  <div className="mt-2 flex items-center gap-2 text-xs theme-text-muted">
                    {!selected ? <span>保留 · {v ? "已取消替换" : row.reason}</span> :
                      <span className="inline-flex items-center gap-1 theme-text-accent">
                        {ready && <Check size={14} />}{ready ? "已替换" : job?.status === "failed" ? "合成失败" : "待替换"}
                      </span>}
                  </div>
                </article>;
              })}
              {!rows?.length && <div className="text-sm text-center py-12 theme-text-muted">暂无对应位置</div>}
            </div>
          </section>
        </div>
      </>}
  </div>;
}
