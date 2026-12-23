import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { LoaderCircle, Replace, SlidersHorizontal } from "lucide-react";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { selection, studio } from "@/lib/clipStudio";

// The card and the preview share a single submission, even during list refreshes.
export function useQuickRemix() {
  const { can } = useAuth();
  const { showToast } = useToast();
  const navigate = useNavigate();
  const [pending, setPending] = useState<number>();
  const current = useRef<number | undefined>(undefined);
  useEffect(() => () => { current.current = undefined; }, []);

  if (!can(PERMS.CLIP_LAB_EXPORT)) return;

  async function start(source: number) {
    if (current.current !== undefined) return;
    current.current = source;
    setPending(source);
    try {
      // The studio chooses the lowest available repeat level and applies existing pins.
      const { plan, version, capacity, taken, conflict } = await studio.plan(source, { trial: false });
      if (current.current !== source) return;
      if (conflict || plan.trial || plan.source_id !== source) {
        showToast("当前方案需要复核，请进入智能裂变查看。", "warning");
        return;
      }
      if (!plan.replaced || taken || !capacity.length) {
        showToast("暂无可生成的新组合，请补充原料或在智能裂变中查看固定画面。", "warning");
        return;
      }
      const result = await studio.generate(source, {
        trial: false, count: 1, version, token: plan.token, selection: selection(plan),
      });
      if (current.current === source) navigate("/clip-lab/outputs?batch=" + result.batch);
    } catch (error) {
      if (current.current === source) showToast(error instanceof Error ? error.message : "生成失败，请重试", "error");
    } finally {
      current.current = undefined;
      setPending(undefined);
    }
  }
  return { pending, start };
}

export function RemixActions({ source, quick }: { source: number; quick: ReturnType<typeof useQuickRemix> }) {
  const path = "/clip-lab/remix/" + source;
  const busy = quick?.pending === source;
  return <div className="@container flex flex-1 min-w-0 h-9 rounded-xl badge-crimson text-xs sm:text-sm font-medium">
    {quick && <button type="button" disabled={quick.pending !== undefined} aria-busy={busy}
      title="按当前固定画面和最低可用重复度生成 1 条正式成片"
      className="flex flex-1 items-center justify-center gap-1 whitespace-nowrap rounded-l-xl hover:bg-[var(--surface-hover)] disabled:opacity-60"
      onClick={() => quick.start(source)}>
      {busy ? <LoaderCircle size={15} className="animate-spin" /> : <Replace size={15} className="hidden @min-[112px]:block" />}
      {busy ? "提交中" : "一键生成"}
    </button>}
    <Link to={path} title="智能裂变 · 调整方案" aria-label="智能裂变 · 调整方案"
      className={"flex items-center justify-center gap-1 hover:bg-[var(--surface-hover)] " +
        (quick ? "w-8 @min-[112px]:w-9 rounded-r-xl border-l border-current/20" : "flex-1 rounded-xl")}>
      <SlidersHorizontal size={15} />{!quick && "智能裂变"}
    </Link>
  </div>;
}
