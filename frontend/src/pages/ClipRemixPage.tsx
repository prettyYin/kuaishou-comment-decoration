import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ArrowLeft, Download, LoaderCircle, Minus, Plus, RefreshCw } from "lucide-react";
import { Modal } from "@/components/Modal";
import { clock, RemixPlayer } from "@/components/clip-lab/RemixPlayer";
import { remixClock } from "@/lib/remixClock";
import { ShotManager } from "@/components/clip-lab/ShotManager";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { remix, type Position, type RemixJob } from "@/lib/clipRemix";
import { percent, seconds, selection, studio, type Output, type Pins, type Snapshot } from "@/lib/clipStudio";

const secondary = "theme-btn-secondary inline-flex items-center justify-center gap-2 px-3 h-9 rounded-xl text-sm disabled:opacity-50";
const primary = "theme-btn-primary inline-flex items-center justify-center gap-2 px-4 h-10 rounded-xl font-medium text-sm disabled:opacity-50";
const path = (source: number) => "/clip-lab/remix/" + source;
const message = (e: unknown) => e instanceof Error ? e.message : "请求失败，请重试";

export function ClipRemixPage() {
  const { sourceId, jobId } = useParams();
  const [params] = useSearchParams();
  const parent = Number(params.get("parent")) || undefined;
  return <Workspace key={[sourceId, jobId, parent].join("/")} source={Number(sourceId)}
    id={Number(jobId) || undefined} parent={parent} />;
}

function Workspace({ source, id, parent }: { source: number; id?: number; parent?: number }) {
  const { can } = useAuth();
  const navigate = useNavigate();
  const allowed = can(PERMS.CLIP_LAB_EXPORT);
  const [pins, setPins] = useState<Pins>();
  const [trial, setTrial] = useState(false);
  const [data, setData] = useState<Snapshot>();
  const [job, setJob] = useState<RemixJob>();
  const [record, setRecord] = useState<Output>();
  const [previous, setPrevious] = useState<number>();
  const [recent, setRecent] = useState<number[]>([]);
  const [jump, setJump] = useState<{ row: Position; play?: boolean }>();
  const [focus, setFocus] = useState<Position>();
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [amount, setAmount] = useState("1");
  const [range, setRange] = useState(false);
  const [level, setLevel] = useState<number>();
  const [retry, setRetry] = useState(0);
  const sequence = useRef(0);
  const delay = useRef<number | undefined>(undefined);
  const plan = job?.plan || data?.plan;
  const ready = job?.status === "ready";
  const count = Number(amount);
  const reload = () => setRetry(v => v+1);

  useEffect(() => {
    const ctrl = new AbortController();
    const seq = ++sequence.current;
    let timer = 0;
    setBusy(true);
    setError("");
    setData(undefined);
    setLevel(undefined);
    remix.recent(source, ctrl.signal).then(setRecent).catch(() => {});
    async function load() {
      try {
        const state = await studio.pins(source);
        const task = id ? await remix.status(id, ctrl.signal) : undefined;
        if (seq !== sequence.current) return;
        if (task && task.plan.source_id !== source) throw new Error("该成片与原片不符");
        setPins(state);
        setJob(task);
        if (task) {
          setJump({ row: task.plan.positions[0] });
          if (task.status === "processing" || task.status === "queued") {
            timer = window.setTimeout(load, 1800);
            return;
          }
          if (task.status !== "ready") throw new Error(task.error || "任务已取消");
          const current = (await studio.outputs({ mine: false, job_id: id })).items[0];
          if (seq !== sequence.current) return;
          setRecord(current);
        }
        const dev = task?.plan.trial ?? false;
        setTrial(dev);
        const next = await studio.plan(source, { trial: dev, parent }, id);
        if (seq !== sequence.current) return;
        setData(next);
        setJump({ row: (task?.plan || next.plan).positions[0] });
      } catch (e) {
        if (seq === sequence.current) setError(message(e));
      } finally {
        if (seq === sequence.current) setBusy(false);
      }
    }
    load();
    return () => { ++sequence.current; ctrl.abort(); clearTimeout(timer); clearTimeout(delay.current); };
  }, [source, id, parent, retry]);

  async function refresh(body: object, dev = trial) {
    const seq = ++sequence.current;
    setTrial(dev);
    setBusy(true);
    setError("");
    try {
      const next = await studio.plan(source, { trial: dev, parent, ...body }, id);
      if (seq !== sequence.current) return;
      setData(next);
      setTrial(dev);
    } catch (e) {
      if (seq === sequence.current) { setTrial(trial); setError(message(e)); }
    }
    finally { if (seq === sequence.current) { setLevel(undefined); setBusy(false); } }
  }

  async function pin(key?: string, remove = false) {
    if (!key && !window.confirm("解除这条原片的全部固定？所有批次和迭代将使用新的固定状态。")) return;
    const request = { key, job: id, remove, version: data?.version ?? pins?.version, confirm: !key };
    setBusy(true);
    setError("");
    try {
      try { await studio.pin(source, request); }
      catch (e) {
        if (!message(e).includes("确认覆盖")) throw e;
        if (!window.confirm(message(e))) return;
        await studio.pin(source, { ...request, confirm: true });
      }
      setPins(await studio.pins(source));
      setFocus(undefined);
      if (!data) reload();
      else await refresh({});
    } catch (e) { setError(message(e)); }
    finally { setBusy(false); }
  }

  const levels = data?.capacity.slice() || [];
  const repeat = record && data ? record.repeat*data.total : data?.repeat || 0;
  const pinnedOnly = data ? Object.fromEntries(Object.entries(selection(data.plan)).filter(([k]) =>
    data.pinned.includes(Number(k.split("/")[0])) && !data.siblings.includes(k))) : {};
  const retaining = !!data && Object.keys(selection(data.plan)).every(k => k in pinnedOnly);
  if (data && !Object.keys(pinnedOnly).length && !levels.some(([n]) => n === data.total)) levels.push([data.total, 0]);
  if (data && !levels.some(([n]) => n === repeat)) levels.push([repeat, 0]);
  levels.sort((a, b) => a[0]-b[0]);
  const index = level ?? Math.max(0, levels.findIndex(([n]) => n === repeat));
  const [value, capacity] = levels[index] || [0, 0];
  const canGenerate = !!data && !!plan?.replaced && !data.taken && capacity > 0 && Number.isSafeInteger(count) && count > 0;
  let low = value, high = value, maximum = capacity;
  for (const [v, available] of [...levels].sort(([a], [b]) => Math.abs(a-value)-Math.abs(b-value))) {
    if (maximum >= count) break;
    if (v === value || !available) continue;
    low = Math.min(low, v); high = Math.max(high, v); maximum += available;
  }
  function slide(i: number) {
    if (!data) return;
    clearTimeout(delay.current);
    ++sequence.current;
    setLevel(i);
    setBusy(true);
    const [target, usable] = levels[i];
    delay.current = window.setTimeout(() => refresh(usable ? { target } : { selection: pinnedOnly }), 140);
  }
  async function generate(widen = false, n = count) {
    if (!data || !canGenerate || busy) return;
    if (!widen && n > capacity) { setRange(true); return; }
    if (data.conflict && !window.confirm("上版有画面与当前固定不同。确认按当前固定覆盖这些位置并生成？")) return;
    setRange(false);
    setBusy(true);
    setError("");
    try {
      const res = await studio.generate(source, { trial, parent, count: n, version: data.version,
        token: data.plan.token, confirm_pins: data.conflict, selection: selection(data.plan), interval: widen ? [low, high] : undefined });
      navigate("/clip-lab/outputs?batch=" + res.batch);
    } catch (e) { setError(message(e)); }
    finally { setBusy(false); }
  }
  return <div className="space-y-4 theme-text-main">
    <header className="flex flex-wrap items-center gap-3">
      <Link className={secondary} to="/clip-lab/sources"><ArrowLeft size={15} />成片库</Link>
      <div className="min-w-0 flex-1 basis-48">
        <h1 className="text-xl font-bold">{id ? "成片对照 #"+id : parent ? "迭代成片 #"+parent : "智能裂变"}</h1>
        <p className="theme-text-muted text-xs truncate mt-1">{plan && (ready ? "成片 " : "预计成片 ") + clock(remixClock(plan).duration) + " · "}{record?.filename || plan?.original_name}</p>
      </div>
      <Link className={secondary} to="/clip-lab/outputs">裂变成片库</Link>
      {recent.length > 0 && <select className="theme-select text-sm rounded-xl px-2 h-9" value={id || 0}
        aria-label="最近生成" onChange={e => navigate(path(source) + (e.target.value === "0" ? "" : "/" + e.target.value))}>
        <option value={0}>{id ? "回到原片" : "最近生成"}</option>
        {Array.from(new Set(id ? [id,...recent] : recent)).map(n => <option key={n} value={n}>成片 #{n}</option>)}
      </select>}
      {!id && <button className={secondary} disabled={busy} onClick={reload}><RefreshCw size={15} />重新匹配</button>}
      {ready && allowed && id && <>
        {!!record && <Link className={secondary} to={path(source)+"?parent="+id}>继续迭代</Link>}
        <button className={primary} onClick={() => remix.download(id).catch(e => setError(message(e)))}><Download size={16} />下载成片</button>
      </>}
    </header>
    {error && <div className="badge-amber rounded-xl p-3 text-sm flex items-center flex-wrap gap-3">{error}
      <button className={secondary} onClick={reload}>刷新</button>
      {!data && pins?.pins.map(p => <button key={p.key} className={secondary} onClick={() => pin(p.key, true)}>解绑 {p.name} · {p.key}</button>)}
    </div>}
    {busy && !data && <p className="theme-text-muted text-sm flex gap-2 items-center"><LoaderCircle size={16} className="animate-spin" />正在核对素材及可用组合…</p>}
    {job && !ready && <p className="text-sm">任务 #{id} · {job.progress}%</p>}
    {data && plan && <section className="glass-panel rounded-2xl p-4 space-y-3">
      <div className="flex flex-wrap gap-x-6 gap-y-3 items-center">
        {id && !record ? <span className="text-sm theme-text-muted">历史试片 · 未记录重复度</span> : <div>
          <p className="text-xs theme-text-muted">画面重复度</p>
          <strong className="tabular-nums text-2xl">{percent(value/data.total)}</strong>
          <span className="ml-2 text-xs theme-text-muted">{seconds(value/data.scale)}</span>
        </div>}
        {!id && <div className="flex-1 basis-48">
          <input type="range" min="0" max={Math.max(0, levels.length-1)} value={index} aria-label="画面重复度"
            aria-valuetext={percent(value/data.total)} className="w-full accent-[var(--accent-1)] block"
            disabled={(!data.capacity.length || (busy && level === undefined))} onChange={e => slide(Number(e.target.value))} />
          <div className="text-xs theme-text-muted flex justify-between mt-2">
            <span>最低 {percent(levels[0][0]/data.total)}</span>
            <button disabled={busy || retaining} onClick={() => refresh({ selection: pinnedOnly })}
              className="hover:underline disabled:no-underline">{data.pins.length ? "保留其余原画面" : "全部保留"}</button>
          </div>
        </div>}
        <div className="text-sm space-y-1">
          <p>{!id && <>本档最多 <strong className="theme-text-accent">{capacity.toLocaleString()}</strong> 条</>}</p>
          <p className="text-xs theme-text-muted">已固定 {data.pins.length} 项 · 替换 {plan.replaced} 处</p>
        </div>
        {record?.parent_available && <button className={secondary} onClick={() => setPrevious(previous ? undefined : record.parent || undefined)}>
          {previous ? "对照最初原片" : "对照上版 #" + record.parent}</button>}
        {!id && allowed && <div className="flex items-center gap-3">
          <div className="flex items-center h-10 border border-[var(--border-strong)] rounded-xl">
            <button aria-label="减少数量" className="p-2" onClick={() => setAmount(String(Math.max(1,count-1)))}><Minus size={14} /></button>
            <input aria-label="生成数量" className="text-center w-14 text-sm bg-transparent" inputMode="numeric"
              value={amount} onChange={e => { if (/^\d*$/.test(e.target.value)) setAmount(e.target.value); }}
              onBlur={() => { if (!Number.isSafeInteger(count) || count < 1) setAmount("1"); }} />
            <button aria-label="增加数量" className="p-2" onClick={() => setAmount(String(count+1))}><Plus size={14} /></button>
          </div>
          <button className={primary} disabled={busy || !canGenerate} onClick={() => generate()}>
            {busy && <LoaderCircle className="animate-spin" size={15} />}生成 {amount || 1} 条</button>
        </div>}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs theme-text-muted items-center">
        {pins?.development && !id && <label className="flex items-center gap-1.5">
          <input type="checkbox" checked={trial} disabled={busy} onChange={() => refresh({}, !trial)} />开发对照 · 允许未清洗的局部素材</label>}
        {trial && <span className="text-amber-600">可能带原字幕，与原声文字不一致{(!id || record) && " · 计入引用及避重"}</span>}
        {!id && <>
          {data.excess && <span>原有同源画面超限，禁止继续添加</span>}
          {data.conflict && <span>固定画面与上版不同，生成前需确认</span>}
          <details className="ml-auto relative"><summary className="cursor-pointer theme-text-accent">查看重复度限制</summary>
            <div className="py-2 space-y-1">{Object.entries(data.limits).map(([reason, ticks]) => <p key={reason}>{reason} · {seconds(ticks/data.scale)}</p>)}
              <p>以当前可生成的最低重复度统计</p>
              <p>整段推荐和一镜到底按素材原时长播放，保留原声与字幕。重复度以最初原片时长为分母。</p>
              <p>每条预计 {(data.estimate/1048576).toFixed(0)} MB</p>
            </div></details>
        </>}
      </div>
      {!id && (!data.capacity.length || !canGenerate || count > capacity) && <p className="text-xs badge-amber p-2 rounded-lg">
        {!data.capacity.length ? "当前固定、原料与历史限制下没有新组合。保留全部原画面时不会生成副本。" :
          data.taken ? "该组合已生成或正在排队，请调整重复度。" : !plan.replaced ? "已全部保留，请降低重复度或解除部分固定。" :
          "本档最多生成 "+capacity+" 条，全部可用档位最多 "+levels.reduce((s,v) => s+v[1],0).toLocaleString()+" 条。"}
      </p>}
    </section>}
    {plan && jump && (!id || ready) && <div className="grid gap-4 lg:grid-cols-[minmax(0,1.08fr)_minmax(375px,1fr)]">
      <RemixPlayer plan={plan} ready={ready ? id : parent} previous={previous} jump={jump} pinned={data?.pinned}
        selection={new Set(plan.positions.filter(r => r.replacement).map(r => r.start_frame))}
        choose={row => { setJump({ row }); setFocus({ ...row }); }} />
      {data && <ShotManager data={data} plan={plan} result={!!id} busy={busy} focus={focus} pin={pin}
        jump={(row, play) => setJump({ row, play })} />}
    </div>}
    {range && data && <Modal open title="当前重复度的组合不足" onClose={() => setRange(false)}>
      <p className="text-sm leading-6">已选 {count} 条，{percent(value/data.total)} 最多生成 {capacity} 条。
        {maximum >= count ? "扩大到 "+percent(low/data.total)+" ～ "+percent(high/data.total)+" 后最多可生成 "+maximum+" 条。" :
          "所有可用档位合计最多 "+maximum+" 条，请减少数量。"}固定和同源限制始终生效。</p>
      <div className="mt-6 flex flex-wrap justify-end gap-2">
        <button className={secondary} onClick={() => setRange(false)}>返回调整</button>
        <button className={secondary} onClick={() => generate(false,capacity)}>仅生成 {capacity} 条</button>
        {maximum >= count && <button className={primary} onClick={() => generate(true)}>确认扩大并生成 {count} 条</button>}
      </div>
    </Modal>}
  </div>;
}
