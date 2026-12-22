import { useCallback, useEffect, useRef, useState } from "react";
import { clipApi, type ClipDetail } from "@/lib/clipLab";
import { sameCuts } from "./reviewClock";

interface Edit {
  cuts: number[];
  select: number | null;
}

export function useCutDraft(source: ClipDetail) {
  const [saved, setSaved] = useState(source);
  const [cuts, setCuts] = useState(source.cuts);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState("");
  const [conflict, setConflict] = useState(false);
  const failed = useRef(false);
  const server = useRef(source);
  const desired = useRef(source.cuts);
  const pending = useRef<Promise<ClipDetail> | null>(null);
  const undo = useRef<Edit[]>([]);
  const redo = useRef<Edit[]>([]);
  const dirty = !sameCuts(cuts, saved.cuts);

  function edit(next: number[], select: number | null) {
    if (sameCuts(next, desired.current)) return;
    undo.current.push({ cuts: desired.current, select });
    if (undo.current.length > 100) undo.current.shift();
    redo.current = [];
    desired.current = next;
    setCuts(next);
  }

  function history(forward: boolean, select: number | null) {
    const previous = (forward ? redo : undo).current.pop();
    if (!previous) return;
    (forward ? undo : redo).current.push({ cuts: desired.current, select });
    desired.current = previous.cuts;
    setCuts(previous.cuts);
    return previous;
  }

  // Never run two PATCHes against the same revision. Edits made during an
  // in-flight request remain local, then save against the returned version.
  const save = useCallback(async (confirm = false): Promise<ClipDetail> => {
    while (pending.current) await pending.current;
    const base = server.current;
    if (sameCuts(desired.current, base.cuts) && (!confirm || base.confirmed)) {
      failed.current = false;
      setProblem("");
      return base;
    }
    const task = clipApi.saveCuts(base.id, desired.current, base.version, confirm);
    pending.current = task;
    setSaving(true);
    setProblem("");
    try {
      const response = await task;
      failed.current = false;
      server.current = response;
      setSaved(response);
      return response;
    } catch (error) {
      failed.current = true;
      if ((error as { status?: number }).status === 409) {
        setConflict(true);
        setProblem("其他窗口已修改切点。重新载入会丢弃本地未保存修改，并使用最新标注。");
      } else {
        setProblem(error instanceof Error ? error.message : "保存未完成，请重试");
      }
      throw error;
    } finally {
      pending.current = null;
      setSaving(false);
    }
  }, []);

  useEffect(() => {
    if (!dirty || saving || problem) return;
    const timer = window.setTimeout(() => void save().catch(() => {}), 550);
    return () => clearTimeout(timer);
  }, [dirty, saving, problem, cuts, save]);

  useEffect(() => {
    if (!dirty && !saving) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty, saving]);

  useEffect(() => () => {
    if (pending.current || (!failed.current && !sameCuts(server.current.cuts, desired.current))) {
      void save().catch(() => {});
    }
  }, [save]);

  return {
    saved, cuts, saving, dirty, problem, conflict, edit, history, save,
    canUndo: undo.current.length > 0, canRedo: redo.current.length > 0,
  };
}
