import { useEffect, useState } from "react";
import { ListChecks, Trash2 } from "lucide-react";
import { useConfirm } from "@/components/ConfirmDialog";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { api } from "@/lib/api";
import { PERMS } from "@/lib/permissions";

type Item = { id: number; created_by: number };

export function useCatalogDelete(kind: "sources" | "assets", items: Item[] | undefined,
  filter: object, onDone: (count: number) => void) {
  const { user, can } = useAuth();
  const confirm = useConfirm();
  const { showToast } = useToast();
  const [busy, setBusy] = useState(false);
  const [selection, setSelection] = useState<number[]>();
  useEffect(() => setSelection(undefined), [filter]);
  const allowed = (item: Item) => can(PERMS.CLIP_LAB_IMPORT) &&
    (user?.id === item.created_by || user?.roles?.some(r => r === "admin" || r === "super_admin"));
  const page = (items || []).filter(allowed).map(item => item.id);
  const ids = page.filter(id => selection?.includes(id));
  const label = kind === "sources" ? "原片" : "原料";
  async function remove(keys: number[], title?: string) {
    if (busy || !keys.length) return;
    const message = kind === "sources"
      ? "从原片库移除。已入库的原料、标注和历史成片保留，重新导入同一文件可恢复原片。"
      : "所选原料将从库中移除，停止用于新匹配。原片、历史成片和未选中的组合或子镜头保留。";
    if (!await confirm({ title: title ? "删除「" + title + "」？" : "删除所选 " + keys.length + " 条" + label + "？",
      message, tone: "danger", confirmText: "确认删除" })) return;
    setBusy(true);
    try {
      const { deleted } = await api.post<{ deleted: number }>("/api/v1/clip-lab/" + kind + "/delete", { ids: keys });
      showToast("已删除 " + deleted + " 条" + label, "success");
      setSelection(undefined);
      onDone(deleted);
    } catch (e) {
      showToast(e instanceof Error ? e.message : "删除失败，请刷新重试", "error");
    } finally {
      setBusy(false);
    }
  }
  const danger = "inline-flex items-center justify-center gap-1.5 text-sm rounded-xl px-3 h-9 text-[var(--tone-rose-text)] hover:bg-[var(--surface-hover)] disabled:opacity-50";
  const bulk = page.length > 0 && (selection ?
    <div className="inline-flex gap-2 items-center text-sm flex-wrap">
      <label className="flex items-center gap-1"><input type="checkbox" checked={ids.length === page.length}
        onChange={e => setSelection(e.target.checked ? page : [])} />全选本页</label>
      <button className={danger} disabled={busy || !ids.length} onClick={() => remove(ids)}>
        <Trash2 size={15} />删除已选（{ids.length}）</button>
      <button disabled={busy} onClick={() => setSelection(undefined)}>取消</button>
    </div> :
    <button className="inline-flex items-center gap-1.5 text-sm h-10 px-3 rounded-xl theme-btn-secondary"
      onClick={() => setSelection([])}><ListChecks size={16} />批量选择</button>);
  const check = (item: Item, name: string) => selection && allowed(item) &&
    <label className="absolute inset-0 z-10 cursor-pointer rounded-2xl has-[:checked]:ring-2 ring-inset ring-[var(--accent-1)]">
      <input type="checkbox" className="absolute top-3 right-3 size-5 accent-[var(--accent-1)]"
        checked={ids.includes(item.id)} aria-label={"选择" + name} disabled={busy}
        onChange={e => setSelection(e.target.checked ? [...ids, item.id] : ids.filter(id => id !== item.id))} />
    </label>;
  const single = (item: Item, name: string) => allowed(item) &&
    <button className={danger} disabled={busy} onClick={() => remove([item.id], name)}>
      <Trash2 size={15} />删除</button>;
  return { bulk, check, single };
}
