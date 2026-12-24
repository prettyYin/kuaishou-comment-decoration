import test from "node:test";
import assert from "node:assert/strict";
import { displayRows } from "../src/components/clip-lab/shotGroups.ts";
import { segmentList } from "../src/components/clip-lab/reviewClock.ts";
import { indexScript } from "../src/components/clip-lab/shotScript.ts";

const segments = segmentList([10, 20, 30, 40, 50], 60);
const fold = (first, last, expanded, kind = "action") => ({
  first_shot: first, last_shot: last, start_frame: (first - 1) * 10, end_frame: last * 10,
  key: kind + first + "-" + last, kind, expanded, tint: { color: kind },
});
const kol = fold(1, 6, true, "kol");
const group = fold(2, 5, true);
const a = fold(2, 3, false);
const b = fold(4, 5, false);
const parts = [a, b];

test("街头采访嵌套普通动作组，福利促销保持独立，子镜不继承段落标签", () => {
  const interview = fold(1, 4, true, "interview");
  const promo = fold(5, 6, false, "promo");
  const { rows, track } = displayRows(segments, [interview, promo], [a], []);
  assert.deepEqual(rows.filter(r => r.header).map(r => [r.group.kind, r.depth]),
    [["interview", 0], ["action", 1], ["promo", 0]]);
  assert.deepEqual(track.map(r => r.end), [10, 30, 40, 60]);
});

test("整段保留的促销闪帧不提示剔除，段外极短镜处理不变", () => {
  const clips = segmentList([10, 12, 30], 32);
  const promo = fold(1, 3, true, "promo");
  const { track } = displayRows(clips, [promo], [], []);
  assert.deepEqual(track.map(r => r.excluded), [false, false, false, true]);
  assert.equal(clips[1].excluded, true);
});

test("推荐段、长组、卖点与单镜逐层展开，时间轴始终完整且没有重叠", () => {
  for (const [open, visible] of [
    [[], [6]], [[0], [1, 5, 6]], [[0, 1], [1, 3, 5, 6]],
    [[0, 1, 2], [1, 2, 3, 5, 6]], [[0, 1, 2, 3], [1, 2, 3, 4, 5, 6]],
    [[0, 2, 3], [1, 5, 6]], [[1, 2, 3], [6]],
  ]) {
    const [parent, ...actions] = [kol, group, ...parts].map((g, i) => ({ ...g, expanded: open.includes(i) }));
    const { track } = displayRows(segments, [parent], actions.reverse(), []);
    assert.deepEqual(track.map(r => r.end / 10), visible);
    assert.deepEqual(track.map(r => r.start / 10), [0, ...visible.slice(0, -1)]);
    assert.ok(track.every(r => r.group.tint.color === "kol"));
  }
});

test("父组与首个子组同起点，当前镜头只在最内层显示一次口播", () => {
  const { rows, track } = displayRows(segments, [kol], [group, { ...a, expanded: true }, b], []);
  assert.deepEqual(rows.filter(r => r.shot === 2).map(r => r.depth), [1, 2, 3]);
  const lines = ["遮盖", "防水"].map((text, i) => ({
    start_ms: 1000 + i * 2000, end_ms: 3000 + i * 2000, text, origin: "audio", edit: null,
  }));
  const cues = indexScript(lines, [0, 1000, 2000, 3000, 4000, 5000, 6000]);
  const current = track.find(r => r.start <= 41 && r.end > 41);
  assert.equal(current.group.key, b.key);
  assert.deepEqual(cues(current.shot, current.group.last_shot).map(c => c.line.text), ["防水"]);
  assert.deepEqual(cues(group.first_shot, group.last_shot).map(c => c.line.text), ["遮盖", "防水"]);
});

test("推荐段与动作组完全重合时保留一次折叠，子组仍可展开", () => {
  const parent = fold(2, 5, true, "kol");
  const { folds, rows } = displayRows(segments, [parent], [group, ...parts], [fold(6, 6, false)]);
  assert.deepEqual(folds.map(g => g.key), [parent.key, a.key, b.key]);
  assert.ok(rows.at(-1).oneTake);
});
