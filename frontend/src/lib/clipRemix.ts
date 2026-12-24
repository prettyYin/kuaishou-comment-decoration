import { api, apiRequest } from "@/lib/api";

interface Range {
  first_shot: number;
  last_shot: number;
  start_frame: number;
  end_frame: number;
  name: string;
  speech: string;
}

export interface Replacement extends Range {
  whole?: "kol" | "one_take" | "interview" | "promo" | null;
  edits?: Record<string, Replacement>;
  asset_id: number;
  source_id: number;
  version: number;
  original_name: string;
  original: boolean;
  segment: number | null;
  duration_ms: number;
  speed: number;
}

export interface Position extends Range {
  start_ms: number;
  end_ms: number;
  requires: string[];
  reason: string;
  replacement: Replacement | null;
}

export interface Plan {
  source_id: number;
  original_name: string;
  version: number;
  has_audio: boolean;
  trial: boolean;
  positions: Position[];
  replaced: number;
  status: "ready" | "partial" | "unchanged";
  token: string;
}

export interface RecentMovie {
  id: number;
  filename: string | null;
  description: string;
  created: string;
}

export interface RemixJob {
  id: number;
  status: "queued" | "processing" | "ready" | "failed" | "cancelled";
  plan: Plan;
  progress: number;
  error: string | null;
  exported: boolean;
  frame_count: number | null;
}

const root = "/api/v1/clip-lab";
const source = (id: number) => root + "/sources/" + id + "/remix";
const output = (id: number) => root + "/remixes/" + id;
export const remix = {
  plan: (id: number, trial: boolean, signal: AbortSignal) =>
    apiRequest<Plan>(source(id), { params: { trial }, signal }),
  create: (plan: Plan, starts: number[]) =>
    api.post<RemixJob>(source(plan.source_id), { token: plan.token, trial: plan.trial, starts }),
  recent: (id: number, signal: AbortSignal) =>
    apiRequest<RecentMovie[]>(source(id) + "es", { params: { details: true }, signal }),
  status: (id: number, signal: AbortSignal) => apiRequest<RemixJob>(output(id), { signal }),
  preview: (id: number, signal: AbortSignal) =>
    apiRequest<Blob>(output(id) + "/preview", { binary: true, signal }),
  async download(id: number) {
    let filename = "";
    const data = await apiRequest<Blob>(output(id) + "/exports", {
      method: "POST", binary: true,
      onHeaders: headers => {
        const utf8 = headers.get("Content-Disposition")?.match(/filename\*=utf-8''([^;]+)/i);
        if (utf8) filename = decodeURIComponent(utf8[1]);
      },
    });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(data);
    a.download = filename || ("换画面_" + id + ".mp4");
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(a.href), 30000);
  },
};
