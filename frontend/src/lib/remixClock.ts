import type { Plan } from "./clipRemix";

// Keep the editor's frame IDs stable. The audio master is the finished movie,
// and each comparison maps through the same original position independently.
export function remixClock(plan?: Plan) {
  let elapsed = 0;
  const spans = (plan?.positions ?? []).map(row => {
    const at = elapsed;
    const duration = row.replacement?.whole ? row.replacement.duration_ms : row.end_ms - row.start_ms;
    elapsed += duration;
    return { at, end: elapsed, row, scale: duration / (row.end_ms - row.start_ms) };
  });
  return {
    duration: elapsed,
    output(ms: number) {
      const s = spans.find(s => s.row.end_ms > ms) ?? spans.at(-1);
      return s ? s.at + (ms-s.row.start_ms)*s.scale : ms;
    },
    original(ms: number) {
      const s = spans.find(s => s.end > ms) ?? spans.at(-1);
      return s ? s.row.start_ms + (ms-s.at)/s.scale : ms;
    },
  };
}
