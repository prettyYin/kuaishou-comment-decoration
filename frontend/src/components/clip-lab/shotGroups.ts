import type { CSSProperties } from "react";
import type { ShotRange } from "@/lib/clipLab";
import type { Segment } from "./reviewClock";

export type Fold = ShotRange & {
  key: string;
  kind: "kol" | "interview" | "promo" | "action";
  tint: CSSProperties;
  expanded: boolean;
};

interface DisplayRow extends Segment {
  shot: number;
  depth: number;
  oneTake?: boolean;
  group?: Fold;
  header?: boolean;
}

// Several ranges can start on one shot. Visit the outermost first, keeping
// the recommendation for equal ranges. Each frame belongs to one track row.
export function displayRows(segments: Segment[], groups: Fold[], actions: Fold[], takes: ShotRange[]) {
  const oneTakes = new Map(takes.map(t => [t.start_frame, t.end_frame]));
  const ranges = [...groups, ...actions].sort((a, b) => a.first_shot - b.first_shot || b.last_shot - a.last_shot);
  const rows: DisplayRow[] = [];
  const folds: Fold[] = [];
  const stack: Fold[] = [];
  let next = 0;
  segments.forEach((s, i) => {
    const shot = i + 1;
    while (stack.length && stack.at(-1)!.last_shot < shot) stack.pop();
    while (ranges[next]?.first_shot === shot) {
      const range = ranges[next++];
      const parent = stack.at(-1);
      if (parent && (!parent.expanded || range.last_shot > parent.last_shot ||
        (shot === parent.first_shot && range.last_shot === parent.last_shot))) continue;
      const group = parent ? { ...range, tint: parent.tint } : range;
      rows.push({ start: group.start_frame, end: group.end_frame, length: group.end_frame - group.start_frame,
        excluded: false, shot, group, header: true, depth: stack.length });
      folds.push(group);
      stack.push(group);
    }
    const group = stack.at(-1);
    if (!group || group.expanded) {
      // A short flash stays in the retained audiovisual section, even when unfolded.
      const retained = stack.some(g => g.kind === "interview" || g.kind === "promo");
      rows.push({ ...s, excluded: s.excluded && !retained, shot, group, depth: stack.length,
        oneTake: oneTakes.get(s.start) === s.end });
    }
  });
  return { rows, folds, track: rows.filter((r) => !r.header || !r.group?.expanded) };
}
