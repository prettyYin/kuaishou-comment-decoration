import assert from "node:assert/strict";
import test from "node:test";
import { remixClock } from "../src/lib/remixClock.ts";

test("comparison seeks map through full recommendations, local edits and natural takes", () => {
  const clock = remixClock({ positions: [
    { start_ms: 0, end_ms: 1000 },
    { start_ms: 1000, end_ms: 5000, replacement: { whole: "kol", duration_ms: 2000 } },
    { start_ms: 5000, end_ms: 6000, replacement: { duration_ms: 1200 } },
    { start_ms: 6000, end_ms: 7000, replacement: { whole: "one_take", duration_ms: 3000 } },
    { start_ms: 7000, end_ms: 7600 },
  ] });
  assert.equal(clock.duration, 7600);
  for (const [original, output] of [[0, 0], [1000, 1000], [4000, 2500], [5000, 3000],
    [5500, 3500], [6000, 4000], [6250, 4750], [7600, 7600]]) {
    assert.equal(clock.output(original), output);
    assert.equal(clock.original(output), original);
  }
  assert.equal(remixClock().output(123), 123);
});
