import { api, apiRequest } from "@/lib/api";
import type { PaginatedResponse } from "@/types/api";

export interface Asset {
  id: number;
  source_id: number;
  original_name: string;
  kind: "kol" | "one_take" | "demo" | "part" | "shot" | "fragment";
  original: boolean;
  display_name: string;
  category: string;
  subtype: string | null;
  person: string | null;
  duration_ms: number;
  first_shot: number;
  last_shot: number;
  start_frame: number;
  end_frame: number;
  usage_count: number;
  has_children: boolean;
  portrait: boolean;
  groups: string[];
  segment: number | null;
  has_profile: boolean;
  continuous: boolean;
}

export interface AssetDetail {
  item: Asset;
  children: Asset[];
  segments: Asset[];
  actions: string[];
  matched_children: number[];
  parent: Asset | null;
  boundaries_ms: number[];
}

export interface Related {
  same_origin: Asset[];
  alternatives: Asset[][];
}

export interface Candidates {
  items: Asset[];
  reason: string | null;
  requires: string[];
}

export interface LibraryImport {
  id: number;
  original_name: string;
  status: "queued" | "processing" | "failed" | "partial" | "ready";
  count: number;
  progress: number;
  errors: string[];
}

const base = "/api/v1/clip-lab/assets";
export const library = {
  list: (params: Record<string, string | number | undefined>, signal: AbortSignal) =>
    apiRequest<PaginatedResponse<Asset>>(base, { params, signal }),
  imports: (params: Record<string, number | undefined>, signal: AbortSignal) =>
    apiRequest<LibraryImport[]>(base + "/imports", { params, signal }),
  retry: (ids: number[]) => api.post<{ queued: number }>(base + "/imports/retry", { ids }),
  detail: (item: Asset, search: string, signal: AbortSignal) =>
    apiRequest<AssetDetail>(base + "/" + item.id, { params: { search, segment: item.segment ?? undefined }, signal }),
  candidates: (item: Asset, keep: boolean, local: boolean, required: string, signal: AbortSignal) =>
    apiRequest<Candidates>(base + "/" + item.id + "/candidates", {
      params: { keep_others: keep, local, required, segment: item.segment ?? undefined }, signal,
    }),
  related: (id: number, keep: boolean, signal: AbortSignal) =>
    apiRequest<Related>(base + "/" + id + "/related", { params: { keep_others: keep }, signal }),
  media: (item: Asset, part: "cover" | "preview", signal: AbortSignal) =>
    apiRequest<Blob>(base + "/" + item.id + "/" + part, {
      params: { segment: item.segment ?? undefined }, binary: true, signal,
    }),
  async download(item: Asset) {
    let disposition = "";
    const file = await apiRequest<Blob>(base + "/" + item.id + "/exports", {
      method: "POST", params: { segment: item.segment ?? undefined }, binary: true,
      onHeaders: headers => { disposition = headers.get("Content-Disposition") ?? ""; },
    });
    const utf8 = disposition.match(/filename\*=utf-8''([^;]+)/i);
    const name = utf8 ? decodeURIComponent(utf8[1]) : disposition.match(/filename="([^"]+)"/i)?.[1];
    if (!name) throw new Error("无法读取原料文件名");
    const link = document.createElement("a");
    link.href = URL.createObjectURL(file);
    link.download = name;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  },
};
