import type { ScriptLine } from "@/lib/clipLab";

export interface TimedLine {
  index: number;
  line: ScriptLine;
  start: number;
  end: number;
}

export function isSpoken(line: ScriptLine) {
  return line.origin !== "screen" && line.is_speech !== false;
}

// Assign the original cue index to each shot in which it is audible. A tiny
// timing error near a cut must not copy an entire sentence to the next shot.
export function indexScript(lines: ScriptLine[], boundaries: number[]) {
  const shots = boundaries.slice(1).map(() => [] as number[]);
  let first = 0;
  // PATCH uses the original array index, even when hidden lines come first.
  lines.forEach((line, index) => {
    if (!isSpoken(line)) return;
    const { start_ms: start, end_ms: end } = line;
    while (first < shots.length && boundaries[first + 1] <= start) first++;
    for (let i = first; i < shots.length && boundaries[i] < end; i++) {
      const from = boundaries[i], to = boundaries[i + 1];
      const overlap = Math.min(end, to) - Math.max(start, from);
      if (overlap >= Math.min(160, (to - from) / 5, (end - start) / 5)) shots[i].push(index);
    }
  });

  // A folded row is the ordered union of its physical shots, independent of
  // any nested groups. Two different readings of the same words stay distinct.
  return (firstShot: number, lastShot: number): TimedLine[] => {
    const from = boundaries[firstShot - 1], to = boundaries[lastShot];
    const indices = new Set(shots.slice(firstShot - 1, lastShot).flat());
    return Array.from(indices).sort((a, b) => a - b).map((index) => ({
      index, line: lines[index],
      start: Math.max(from, lines[index].start_ms),
      end: Math.min(to, lines[index].end_ms),
    }));
  };
}
