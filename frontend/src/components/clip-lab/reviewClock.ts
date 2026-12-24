import type { ClipDetail } from "@/lib/clipLab";

export const MIN_CLIP_FRAMES = 4;

// Half-open intervals. The final boundary is the end timestamp, not the last frame PTS.
export function frameTime(source: ClipDetail, frame: number) {
  return frame >= source.frame_count ? source.duration_ms : source.frame_times_ms[Math.max(0, frame)];
}

export function frameAt(source: ClipDetail, ms: number) {
  let first = 0;
  let end = source.frame_count;
  while (first < end) {
    const mid = Math.floor((first + end) / 2);
    if (source.frame_times_ms[mid] <= ms) first = mid + 1;
    else end = mid;
  }
  return Math.max(0, first - 1);
}

export function timecode(ms: number, decimals = true) {
  const hundredths = Math.floor(ms / 10);
  const s = Math.floor(hundredths / 100);
  const two = (n: number) => String(n).padStart(2, "0");
  return two(Math.floor(s / 60)) + ":" + two(s % 60) + (decimals ? "." + two(hundredths % 100) : "");
}

export function segmentList(cuts: number[], count: number) {
  return [0, ...cuts].map((start, i) => {
    const end = cuts[i] ?? count;
    return { start, end, length: end - start, excluded: end - start < MIN_CLIP_FRAMES };
  });
}

export type Segment = ReturnType<typeof segmentList>[number];

export function sameCuts(a: number[], b: number[] | null) {
  return b !== null && a.length === b.length && a.every((value, i) => value === b[i]);
}
