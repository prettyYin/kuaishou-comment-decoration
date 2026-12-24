import { api, apiRequest } from "@/lib/api";
import type { OriginalRange } from "./clipLab";
import type { Plan } from "./clipRemix";

export interface ShotNode {
  section?: OriginalRange["kind"];
  slot?: string;
  key: string;
  first: number;
  last?: number;
  start_ms: number;
  end_ms: number;
  name: string;
  speech: string;
  children: ShotNode[];
}
export interface Pins {
  version: number;
  pins: { key: string; name: string; job: number | null }[];
  development: boolean;
}
export interface Snapshot extends Pins {
  conflict: boolean;
  plan: Plan;
  tree: ShotNode[];
  capacity: [number, number][];
  limits: Record<string, number>;
  repeat: number;
  total: number;
  scale: number;
  estimate: number;
  available: number;
  taken: boolean;
  excess: boolean;
  pinned: number[];
  choices: number[];
  siblings: string[];
}
export interface Output {
  id: number;
  brand_id: number;
  spu_id: number;
  source: number;
  parent: number | null;
  parent_available: boolean;
  batch: string;
  name: string;
  filename: string | null;
  author: string;
  brand: string;
  product: string;
  user_id: number;
  time: string;
  trial: boolean;
  repeat: number;
  seconds: number;
  replaced: number;
  progress: number;
  status: "ready" | "failed" | "processing" | "queued" | "cancelled";
  paused: boolean;
  error: string | null;
  mine: boolean;
  manageable: boolean;
}

const root = "/api/v1/clip-lab/studio/";
const outputs = root + "outputs";
export const percent = (n: number) => (n*100).toFixed(2).replace(/\.?0+$/, "") + "%";
export const seconds = (n: number) => n.toFixed(2) + " 秒";
export function selection(plan: Plan) {
  const choices: Record<string, (number | null)[]> = {};
  for (const row of plan.positions) {
    const item = row.replacement;
    if (!item) continue;
    choices[row.start_frame] = [item.asset_id, item.segment];
    for (const [at, edit] of Object.entries(item.edits || {})) {
      choices[row.start_frame + "/" + at] = [edit.asset_id, edit.segment];
    }
  }
  return choices;
}
export const studio = {
  pins: (id: number) => api.get<Pins>(root + id + "/locks"),
  pin: (id: number, body: object) => api.post<Pins>(root + id + "/locks", body),
  plan: (id: number, body: object, result?: number) =>
    api.post<Snapshot>(root + id + "/plan", body, { result }),
  generate: (id: number, body: object) =>
    api.post<{ batch: string; ids: number[] }>(root + id + "/batches", body),
  outputs: (params: Record<string, string | number | boolean | undefined>) =>
    api.get<{ items: Output[]; admin: boolean }>(outputs, params),
  manage: (id: number, action: "cancel" | "retry") => api.post(outputs + "/" + id + "/" + action, {}),
  remove: (ids: number[]) => api.post(outputs + "/delete", { ids }),
  cover: (id: number, signal: AbortSignal) =>
    apiRequest<Blob>(outputs + "/" + id + "/cover", { binary: true, signal }),
  async zip(ids: number[]) {
    const file = await apiRequest<Blob>(outputs + "/zip", { method: "POST", body: { ids }, binary: true });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(file);
    a.download = "裂变成片.zip";
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(a.href), 30000);
  },
};
