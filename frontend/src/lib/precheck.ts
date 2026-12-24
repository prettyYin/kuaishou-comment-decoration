import { apiRequest } from "@/lib/api";
import type { Cue, Hit, Rule } from "./precheckRules";
import { scan } from "./precheckRules";

export type MediaSource = { name: string; product?: string; scope?: [number,number]; id?: number; file?: File };
export type Analysis = {
  width: number; height: number; duration: number; audio: boolean; interval?: number;
  warnings: string[]; lines: Cue[];
};
export type Row = Cue & { id: number; hits: Hit[]; imported?: boolean };
export const actions = { caption: "改写字幕", mask: "遮挡文字", mute: "片段静音", voice: "替换口播", shot: "片内换画面", cut: "剪掉片段", keep: "保留原句" };
export type Edit = {
  action: keyof typeof actions;
  start: number; end: number; text: string; y: number; height: number; offset: number; recording?: File;
};

export function review(lines: Cue[], srt: Cue[], rules: Rule[]): Row[] {
  return [...lines, ...srt].sort((a,b) => a.start - b.start).map((line, id, list) => {
    const next = list[id+1];
    const context = next && next.source === line.source && next.start - line.end < 1.2 ? next.text : "";
    return { ...line, id, hits: scan(line.text, line.source, rules, context), imported: srt.includes(line) };
  });
}

const root = "/api/v1/clip-lab/precheck";
function form(source: MediaSource) {
  const data = new FormData();
  if (source.file) data.append("video", source.file);
  else if (source.id) data.append("output_id", String(source.id));
  return data;
}

export function analyze(source: MediaSource, signal: AbortSignal) {
  return apiRequest<Analysis>(root + "/analyze", { method: "POST", isFormData: true, body: form(source), signal });
}

export function repair(source: MediaSource, edits: Edit[], signal: AbortSignal) {
  const body = form(source);
  body.append("plan", JSON.stringify(edits.map(({recording, ...edit}) => {
    if (recording && edit.action === "voice") body.append("recordings", recording);
    return edit;
  })));
  return apiRequest<Blob>(root + "/render", { method: "POST", isFormData: true, body, binary: true, signal });
}

export function download(blob: Blob, name: string) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}

export function report(data: object, name: string) {
  download(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }), name + "_预审报告.json");
}

export const time = (s: number) => String(Math.floor(s / 60)).padStart(2, "0") + ":" +
  (Math.floor(s * 10) % 600 / 10).toFixed(1).padStart(4, "0");
