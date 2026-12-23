import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, Check, ChevronLeft, ChevronRight, CheckCircle2, FileVideo, Keyboard, LoaderCircle, PencilLine, Redo2, RotateCcw, Save, Tags, Trash2, Undo2 } from "lucide-react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { GlassCard } from "@/components/GlassCard";
import { Modal } from "@/components/Modal";
import { useConfirm } from "@/components/ConfirmDialog";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { clipApi, type ClipDetail } from "@/lib/clipLab";
import { ExportAction } from "@/components/clip-lab/ExportAction";
import { ReviewDeck } from "@/components/clip-lab/ReviewDeck";
import { ReviewTimeline } from "@/components/clip-lab/ReviewTimeline";
import { GroupLabels, useRecommendations } from "@/components/clip-lab/RecommendationList";
import { displayRows } from "@/components/clip-lab/shotGroups";
import { SourceFrames } from "@/components/clip-lab/SourceFrame";
import { ThumbnailSheets } from "@/components/clip-lab/ShotThumbnail";
import { sameCuts, segmentList } from "@/components/clip-lab/reviewClock";
import { useCutDraft } from "@/components/clip-lab/useCutDraft";
import { usePreview } from "@/components/clip-lab/usePreview";
import "@/components/clip-lab/review.css";

const libraryPath = "/clip-lab/library";

function ShortcutHelp({ close }: { close: () => void }) {
  const keys = [
    ["空格", "播放或暂停，对照时循环播放切点前后各半秒"],
    ["← / →", "逐帧查看，对照时前移或后移切点"],
    ["↑ / ↓", "检查上一个或下一个切点"],
    ["S", "在当前帧前添加切点"],
    ["Delete", "删除选中切点，合并左右两镜"],
    ["Ctrl + Z", "撤销上次操作"],
    ["Ctrl + Shift + Z", "重做"],
    ["Ctrl + S", "保存草稿"],
    ["Esc", "退出切点对照"],
  ];
  return (
    <Modal open onClose={close} title="操作说明" subtitle="帧号从 0 开始，切点表示下一镜的第一帧。">
      <div className="space-y-3">
        {keys.map(([key, action]) => (
          <div key={key} className="flex items-center gap-3 text-sm justify-between">
            <span>{action}</span>
            <kbd className="shrink-0 rounded-lg px-2 py-1 text-xs border border-[var(--border-subtle)] bg-[var(--surface)]">{key}</kbd>
          </div>
        ))}
        <p className="pt-3 text-xs text-[var(--text-muted)] border-t border-[var(--border-subtle)]">
          草稿会自动保存。确认标注后可随时恢复确认值。试导出按当前已保存的切点分段，1～3 帧的独立残片连同对应音频自动剔除，原片不受影响。
        </p>
      </div>
    </Modal>
  );
}

function Review({ source, reload }: { source: ClipDetail; reload: () => void }) {
  const confirm = useConfirm();
  const { showToast } = useToast();
  const { can } = useAuth();
  const navigate = useNavigate();
  const preview = usePreview(source);
  const range = new URLSearchParams(location.search);
  const [start, setStart] = useState(() => Number(range.get("frame")));
  const [end, setEnd] = useState(() => Number(range.get("end")));
  const scoped = Number.isInteger(start) && Number.isInteger(end) && start >= 0 && start < end && end <= source.frame_count;
  const initialFrame = useRef(scoped ? start : 0);
  useEffect(() => { preview.seek(initialFrame.current); }, [preview.seek]);
  const [cut, setCut] = useState<number | null>(null);
  const previousFrame = useRef(0);
  const [help, setHelp] = useState(false);
  const [committing, setCommitting] = useState(false);
  const draft = useCutDraft(source);
  const { cuts, saved, saving, dirty, problem, conflict } = draft;
  const segments = useMemo(() => segmentList(cuts, source.frame_count), [cuts, source.frame_count]);
  const recommendations = useRecommendations(saved, saving || dirty || committing || conflict, segments);
  // Preserve the original shot numbers and frame clock. A collapsed parent must
  // not hide the selected child, and neighbouring footage is for context only.
  const inside = (s: { start_frame: number; end_frame: number }) => s.start_frame >= start && s.end_frame <= end;
  const focused = scoped ? displayRows(segments, recommendations.visibleGroups.filter(inside),
    recommendations.actions.filter(inside), recommendations.data?.one_takes ?? []) : null;
  const overlaps = (s: { start: number; end: number }) => s.start < end && start < s.end;
  const selected = focused ? { ...recommendations, rows: focused.rows.filter(overlaps),
    track: focused.track.filter(overlaps), folds: focused.folds } : recommendations;
  const canInspect = (n: number) => !scoped || (n >= start && n <= end);
  const reviewCuts = cuts.filter(canInspect);
  const removed = segments.filter((s) => s.excluded).length;
  const current = cut ?? preview.frame;
  const confirmed = saved.confirmed && !dirty && !saving;
  const onBoundary = reviewCuts.includes(current);

  function inspect(n: number | null) {
    if (n != null && !canInspect(n)) return;
    if (n != null && cut == null) previousFrame.current = preview.frame;
    preview.seek(n ?? previousFrame.current);
    setCut(n);
  }

  function visit(next: boolean) {
    const value = next ? reviewCuts.find((n) => n > current) : reviewCuts.filter((n) => n < current).at(-1);
    if (value !== undefined) inspect(value);
  }

  function seek(frame: number) {
    setCut(null);
    preview.seek(frame);
  }

  function add() {
    if (!canInspect(current) || onBoundary || current === 0 || committing) return;
    preview.pause();
    draft.edit([...cuts, current].sort((a, b) => a - b), cut);
  }

  function remove(n: number) {
    if (!reviewCuts.includes(n) || committing) return;
    draft.edit(cuts.filter((p) => p !== n), n);
    seek(n);
  }

  function move(n: number) {
    if (cut == null || n === cut || committing) return;
    const i = cuts.indexOf(cut);
    if (n <= (cuts[i - 1] ?? 0) || n >= (cuts[i + 1] ?? source.frame_count)) return;
    if (scoped && cut === start) setStart(n);
    if (scoped && cut === end) setEnd(n);
    draft.edit(cuts.map((p) => p === cut ? n : p), cut);
    preview.seek(n);
    setCut(n);
  }

  function undo(forward: boolean) {
    if (committing) return;
    const previous = draft.history(forward, cut);
    if (!previous) return;
    if (previous.select != null && previous.cuts.includes(previous.select)) inspect(previous.select);
    else seek(current);
  }

  async function save(freeze: boolean) {
    if (committing || conflict) return;
    if (freeze) {
      preview.pause();
      if (!await confirm({
        title: "确认并保存切点标注",
        message: "当前共有 " + segments.length + " 个镜头，其中 " + removed + " 个独立残片会在试导出时剔除。确认后可继续编辑草稿，或恢复到本次确认值。",
        confirmText: "确认切点",
        tone: "warning",
      })) return;
    }
    setCommitting(freeze);
    try {
      await draft.save(freeze);
      showToast(freeze ? "切点标注已确认" : "草稿已保存", "success");
    } catch {
      // The persistent message below offers retry or conflict recovery.
    } finally {
      setCommitting(false);
    }
  }

  async function leave() {
    preview.pause();
    if (dirty || saving) {
      const result = !conflict && await draft.save().catch(() => null);
      if (!result) {
        if (!await confirm({ title: "仍有未保存的切点", message: "离开将丢失本次未保存的修改。", confirmText: "仍然离开" })) return;
      }
    }
    navigate(libraryPath);
  }

  function restore(values: number[]) {
    if (committing) return;
    draft.edit(values, cut);
    seek(current);
  }

  useEffect(() => {
    function keydown(event: KeyboardEvent) {
      if (help || committing || event.defaultPrevented || event.altKey || document.querySelector('[aria-modal="true"],.theme-modal')) return;
      const el = event.target instanceof HTMLElement ? event.target : null;
      if (el?.isContentEditable || el?.matches("input:not(.clip-scrub,.clip-position),select,textarea")) return;
      const key = event.key.toLowerCase();
      if (document.fullscreenElement && ![" ", "arrowleft", "arrowright"].includes(key)) return;
      if (event.ctrlKey || event.metaKey) {
        if (key === "s") void save(false);
        else if (key === "z") undo(event.shiftKey);
        else return;
      } else if (key === "escape" && cut != null && !document.fullscreenElement) inspect(null);
      else if (key === " " && (!el?.closest("button,a") || el.closest(".clip-review"))) {
        if (!event.repeat) preview.toggle(cut);
      }
      else if (key === "arrowleft" || key === "arrowright") {
        const n = current + (key === "arrowleft" ? -1 : 1);
        if (cut != null) move(n);
        else seek(n);
      }
      else if (key === "arrowup" || key === "arrowdown") visit(key === "arrowdown");
      else if (key === "s") add();
      else if (key === "delete") remove(current);
      else return;
      event.preventDefault();
    }
    window.addEventListener("keydown", keydown);
    return () => window.removeEventListener("keydown", keydown);
  });

  return (
    <section className="clip-review">
      <div className="flex justify-between gap-3 items-center flex-wrap">
        <div className="flex items-center gap-3 flex-wrap min-w-0">
          <button type="button" className="clip-icon" aria-label="返回原料库" title="返回原料库" onClick={() => void leave()}>
            <ArrowLeft size={20} />
          </button>
          <h1 className="text-2xl font-extrabold">{scoped ? "原料校对" : "切点校对"}</h1>
          <span className="border-l border-[var(--border-strong)] pl-3 max-w-full min-w-0 flex">
            <span className="clip-product" title={source.brand_name + " / " + source.spu_name}>
              <Tags size={15} /><span className="truncate">{source.spu_name}</span>
            </span>
          </span>
        </div>
        <div className="flex gap-2 flex-wrap">
          <button type="button" className="clip-button theme-btn-secondary" onClick={() => { preview.pause(); setHelp(true); }}>
            <Keyboard size={16} />快捷键
          </button>
          {can(PERMS.CLIP_LAB_EXPORT) && <ExportAction source={saved} count={segments.length - removed}
            disabled={saving || dirty || committing || conflict} pause={preview.pause} />}
        </div>
      </div>
      <div className="clip-file-line">
        <div className="clip-file">
          <FileVideo size={17} />
          <span className="truncate font-medium flex-1" title={source.original_name}>{source.original_name}</span>
          <button type="button" className="clip-save-state" disabled={!!conflict || saving || committing}
            onClick={() => void save(false)} title={"保存草稿（Ctrl+S） · " + source.engine + " · v" + saved.version}>
            {saving ? <LoaderCircle size={14} className="animate-spin" /> : dirty ? <PencilLine size={14} /> : <Check size={14} />}
            {problem ? "未保存" : saving ? "保存中" : dirty ? "保存草稿" : confirmed ? "已确认" : "草稿已保存"}
          </button>
        </div>
        {cut == null && <GroupLabels state={recommendations} preview={preview} source={saved} />}
        <button type="button" className="clip-button theme-btn-primary" onClick={() => void save(true)}
          disabled={confirmed || committing || conflict} title="保存并确认当前切点">
          {confirmed ? <CheckCircle2 size={16} /> : <Save size={16} />}{confirmed ? "标注已确认" : "保存标注"}
        </button>
      </div>
      {problem && (
        <div role="alert" className="clip-alert badge-rose">
          <span>{problem}</span>
          <button type="button" className="clip-link" onClick={conflict ? reload : () => void save(false)}>
            {conflict ? "重新载入" : "重试保存"}
          </button>
        </div>
      )}
      <ReviewDeck source={saved} unsaved={saving || dirty || committing || conflict}
        segments={segments} preview={preview} cut={cut} recommendations={selected}
        onInspect={inspect} moveCut={move} deleteCut={remove} />
      <ReviewTimeline source={source} segments={segments} frame={preview.frame} cut={cut}
        onSeek={seek} onInspect={inspect} onAdd={add}
        recommendations={recommendations}>
        <div className="flex gap-1 items-center">
          <button className="clip-icon" title="上一切点（↑）" aria-label="检查上一切点" type="button"
            disabled={!reviewCuts.some((n) => n < current)} onClick={() => visit(false)}><ChevronLeft size={17} /></button>
          <button className="clip-icon" title="下一切点（↓）" aria-label="检查下一切点" type="button"
            disabled={!reviewCuts.some((n) => n > current)} onClick={() => visit(true)}><ChevronRight size={17} /></button>
        </div>
        {removed > 0 && <span className="clip-badge badge-amber" title="自动剔除独立成段的 1～3 帧残片及对应音频，不改写原片">
          导出剔除 {removed} 段残片
        </span>}
        <div className="clip-toolbar">
          {cut == null && <button type="button" className="clip-link" disabled={!onBoundary} onClick={() => remove(current)}>
            <Trash2 size={14} />删除切点
          </button>}
          <button type="button" className="clip-link" disabled={!draft.canUndo} onClick={() => undo(false)} title="Ctrl+Z">
            <Undo2 size={14} />撤销
          </button>
          <button type="button" className="clip-link" disabled={!draft.canRedo} onClick={() => undo(true)} title="恢复刚刚撤销的编辑（Ctrl+Shift+Z）">
            <Redo2 size={14} />重做
          </button>
          {!scoped && saved.confirmed_cuts != null && <button type="button" className="clip-link"
            disabled={sameCuts(cuts, saved.confirmed_cuts)} onClick={() => restore(saved.confirmed_cuts!)}>
            <RotateCcw size={14} />恢复确认值
          </button>}
          <button type="button" className="clip-link" disabled={scoped || sameCuts(cuts, source.original_cuts)}
            title="恢复首次自动识别的切点，可撤销"
            onClick={() => restore(source.original_cuts)}><RotateCcw size={14} />恢复默认</button>
        </div>
      </ReviewTimeline>
      {help && <ShortcutHelp close={() => setHelp(false)} />}
    </section>
  );
}

export function ClipReviewPage() {
  const { sourceId } = useParams();
  const [source, setSource] = useState<ClipDetail>();
  const [error, setError] = useState("");
  const [generation, setGeneration] = useState(0);
  const reload = () => setGeneration((old) => old + 1);
  useEffect(() => {
    let active = true;
    setSource(undefined);
    setError("");
    const id = Number(sourceId);
    if (!Number.isSafeInteger(id) || id <= 0) {
      setError("无效的成片编号");
      return;
    }
    clipApi.detail(id)
      .then((result) => {
        if (!active) return;
        if (result.status !== "ready") {
          setError(result.error || "成片分析尚未完成，请稍后重试");
        } else if (!result.frame_count || result.frame_times_ms.length !== result.frame_count || !result.duration_ms) {
          setError("原帧索引不可用，请重新分析成片");
        } else setSource(result);
      })
      .catch((err: Error) => { if (active) setError(err.message || "成片读取失败"); });
    return () => { active = false; };
  }, [sourceId, generation]);
  if (!source || source.id !== Number(sourceId)) {
    return <GlassCard className="p-10 text-sm flex flex-col gap-4 items-center">
      {error ? <>
        <p role="alert">{error}</p>
        <div className="flex items-center gap-3">
          <Link className="theme-btn-secondary rounded-xl px-4 py-2" to={libraryPath}>返回原料库</Link>
          <button type="button" className="theme-btn-primary rounded-xl px-4 py-2 cursor-pointer" onClick={reload}>重新加载</button>
        </div>
      </> : <><LoaderCircle className="animate-spin" />读取成片与帧索引…</>}
    </GlassCard>;
  }
  return <SourceFrames key={source.id} sourceId={source.id}>
    <ThumbnailSheets sourceId={source.id}>
      <Review source={source} reload={reload} />
    </ThumbnailSheets>
  </SourceFrames>;
}
