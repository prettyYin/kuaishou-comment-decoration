import { api, apiRequest } from "@/lib/api";
import type { PaginatedResponse } from "@/types/api";

export interface ClipSource {
  id: number
  brand_id: number
  spu_id: number
  brand_name: string
  spu_name: string
  original_name: string
  size_bytes: number
  created_at: string
  created_by: number
  creator_name: string
  status: 'queued' | 'processing' | 'ready' | 'failed'
  progress: number // 0–100
  error: string | null
  duration_ms: number
  frame_count: number
  width: number
  height: number
  fps: number
  has_audio: boolean
  segment_count: number
  confirmed: boolean
}
export interface ClipDetail extends ClipSource {
  can_review: boolean
  engine: string
  script_enabled: boolean
  clean_enabled: boolean
  frame_times_ms: number[]
  cuts: number[]
  original_cuts: number[]
  confirmed_cuts: number[] | null
  version: number
}
export interface ThumbnailIndex {
  frames: number[];
  columns: number;
  rows: number;
}
export type AudioTrack = "original" | "vocals" | "music";
export interface ScriptLine {
  start_ms: number;
  end_ms: number;
  text: string;
  origin: "audio" | "matched" | "confirmed" | "screen";
  is_speech?: boolean | null;
  edit: string | null;
}
export interface ClipScript {
  job_id: number;
  status: ClipSource["status"];
  progress: number;
  error: string | null;
  revision: number;
  separated: boolean;
  ocr: boolean;
  lines: ScriptLine[];
}
export interface ClipExport {
  id:number
  status:'queued'|'processing'|'ready'|'failed'
  progress:number
  error:string|null
}
export type VolcService = "ark" | "mediakit";
export interface VolcKeyStatus {
  configured: boolean;
  verified_at: string | null;
  seed_visible: boolean | null;
}
export interface CleanTrial {
  engine: "propainter";
  shot: number;
  start_frame: number;
  end_frame: number;
  fps: number;
  height: number;
  input_width: number;
  input_height: number;
  times: { inference: number; total: number };
  device: string | null;
  peak_mib: number | null;
  reference: CloudJob | null;
}
export interface CloudJob extends ClipExport {
  timing: { duration_s: number | null; cloud_s: number | null; total_s: number | null } | null;
  shot: number | null;
  count: number;
  resume: boolean;
  blocked: boolean;
}
export interface CleanJob {
  originals: OriginalRange[];
  version: number;
  configured: boolean;
  jobs: CloudJob[];
  trial: CleanTrial | null;
}
export type GroupCategory = "person" | "celebrity" | "creator" | "exclude";
export interface ShotRange {
  start_frame: number;
  end_frame: number;
  first_shot: number;
  last_shot: number;
}
export interface OriginalRange extends ShotRange {
  kind: "one_take" | "kol" | "interview" | "promo";
}
export interface OriginalItem extends OriginalRange {
  source_id: number;
  version: number;
  original_name: string;
  has_audio: boolean;
  duration_ms: number;
  ready: boolean;
  replace_scope: "whole";
}
export interface Recommendation extends ShotRange {
  speech_ratio: number;
  start_score: number | null;
  end_score: number | null;
  start_check: number | null;
  end_check: number | null;
  inner_score: number | null;
  cues: string[];
  opening: string;
  closing: string;
  category: GroupCategory | null;
  person: string | null;
  matches: { source_id: number; original_name: string; first_shot: number; last_shot: number }[];
}
export interface Recommendations {
  version: number;
  status: ClipSource["status"] | "disabled" | "skipped" | "missing";
  progress: number;
  message: string | null;
  stale: boolean;
  editable: boolean;
  one_takes: ShotRange[];
  sections: (ShotRange & { kind: "interview" | "promo" })[];
  groups: Recommendation[];
  actions: (ShotRange & { parts?: ShotRange[] })[];
}

const path = "/api/v1/clip-lab";
const source = (id: number) => `${path}/sources/${id}`;
const binary = (url: string, signal?: AbortSignal) => apiRequest<Blob>(url, { binary: true, signal });

export interface UploadProgress {
  upload_id: number;
  chunk_size: number;
  received: number[];
}
export interface ImportResult {
  source_id: number;
  duplicate: boolean;
}

export interface ClipFilters {
  creators: { id: number; name: string }[];
  batches: { id: string; created_at: string; count: number }[];
}

export const clipApi = {
  filters: (signal?: AbortSignal) => apiRequest<ClipFilters>(path + "/filters", { signal }),
  list: (params: Record<string, number | string | undefined>, signal?: AbortSignal) =>
    apiRequest<PaginatedResponse<ClipSource>>(`${path}/sources`, { params, signal }),
  detail: (id: number) => api.get<ClipDetail>(source(id)),
  script: (id: number, signal?: AbortSignal) =>
    apiRequest<ClipScript>(source(id) + "/script", { signal }),
  retryScript: (id: number) => api.post<ClipScript>(source(id) + "/script/retry"),
  editLine: (id: number, script: ClipScript, index: number, text: string | null) =>
    api.patch<ClipScript>(source(id) + "/script", { job_id: script.job_id, revision: script.revision, index, text }),
  scriptTrack: (id: number, track: Exclude<AudioTrack, "original">, signal: AbortSignal) =>
    binary(source(id) + "/script/tracks/" + track, signal),
  originals: (id: number, signal: AbortSignal) =>
    apiRequest<OriginalItem[]>(source(id) + "/originals", { signal }),
  original: (item: OriginalItem, signal: AbortSignal) =>
    binary(source(item.source_id) + "/originals/" + [item.version, item.start_frame, item.end_frame].join("/"), signal),
  replaceOriginal: (target: OriginalItem, candidate: OriginalItem) =>
    apiRequest<Blob>(source(target.source_id) + "/originals/replace", {
      method: "POST", binary: true, body: {
        version: target.version, start_frame: target.start_frame, end_frame: target.end_frame,
        candidate_id: candidate.source_id, candidate_version: candidate.version,
        candidate_start: candidate.start_frame, candidate_end: candidate.end_frame,
      },
    }),
  groups: (id: number, signal?: AbortSignal) =>
    apiRequest<Recommendations>(source(id) + "/recommendations", { signal }),
  regroup: (id: number, version: number) =>
    api.post<Recommendations>(source(id) + "/recommendations", { version }),
  oneTake: (id: number, version: number, start: number, end: number, enabled: boolean) =>
    api.patch<Recommendations>(source(id) + "/one-take", {
      version, start_frame: start, end_frame: end, enabled,
    }),
  labelGroup: (id: number, version: number, group: Recommendation, category: GroupCategory | null, person: string) =>
    api.patch<Recommendations>(source(id) + "/recommendations/label", {
      version, start_frame: group.start_frame, end_frame: group.end_frame, category, person,
    }),
  preview: (id: number, signal?: AbortSignal) => binary(`${source(id)}/preview`, signal),
  volcStatus: (service: VolcService) => api.get<VolcKeyStatus>(`${path}/volcengine/keys/${service}`),
  volcVerify: (service: VolcService, key?: string) =>
    api.put<VolcKeyStatus>(`${path}/volcengine/keys/${service}`, key ? { key } : null),
  volcClear: (service: VolcService) => api.delete<VolcKeyStatus>(`${path}/volcengine/keys/${service}`),
  cleanStatus: (id: number, signal: AbortSignal) =>
    apiRequest<CleanJob>(source(id) + "/clean", { signal }),
  startClean: (id: number, version: number, shot: number | null) =>
    api.post<CloudJob>(source(id) + "/clean", { version, shot, consent: "upload-to-mediakit" }),
  cleanPreview: (job: number, signal: AbortSignal) => binary(`${path}/clean/${job}/preview`, signal),
  cleanTrial: (id: number, version: number, signal: AbortSignal) =>
    binary(`${source(id)}/clean/trial/${version}/shot`, signal),
  cleanFrame: (job: number, n: number, signal?: AbortSignal) => binary(`${path}/clean/${job}/frames/${n}`, signal),
  cleanDownload: (job: number, full: boolean) => binary(`${path}/clean/${job}/download?full=${full}`),
  cover: (id: number, signal?: AbortSignal) => binary(`${source(id)}/cover`, signal),
  thumbnailIndex: (id: number, signal?: AbortSignal) =>
    apiRequest<ThumbnailIndex | null>(source(id) + "/thumbnails", { signal }),
  thumbnailSheet: (id: number, page: number, signal?: AbortSignal) =>
    binary(`${source(id)}/thumbnails/${page}`, signal),
  frame: (id: number, n: number, signal?: AbortSignal) => binary(`${source(id)}/frames/${n}`, signal),
  saveCuts: (id: number, cuts: number[], version: number, confirm: boolean) =>
    api.patch<ClipDetail>(`${source(id)}/cuts`, { cuts, version, confirm }),
  startExport: (id: number, version: number) => api.post<ClipExport>(`${source(id)}/exports`, { version }),
  exportStatus: (id: number) => api.get<ClipExport>(`${path}/exports/${id}`),
  downloadExport: (id: number) => binary(`${path}/exports/${id}/download`),
  retry: (id: number) => api.post(`${source(id)}/retry`),
  beginUpload: (brand_id: number, spu_id: number, batch_id: string, file: File, destination: "benchmark" | "material") =>
    api.post<UploadProgress>(`${path}/uploads`, { brand_id, spu_id, batch_id, destination, filename: file.name, size_bytes: file.size }),
  progress: (id: number) => api.get<UploadProgress>(`${path}/uploads/${id}`),
  uploadPart(id: number, n: number, blob: Blob) {
    const body = new FormData();
    body.append("file", blob, "part");
    return apiRequest(`${path}/uploads/${id}/parts/${n}`, { method: "PUT", body, isFormData: true });
  },
  complete: (id: number) => api.post<ImportResult>(`${path}/uploads/${id}/complete`),
};
