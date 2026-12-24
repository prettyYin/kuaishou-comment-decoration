import test from "node:test";
import assert from "node:assert/strict";
import { indexScript } from "../src/components/clip-lab/shotScript.ts";

const line = (start_ms, end_ms, text, origin = "audio") => ({ start_ms, end_ms, text, origin, edit: null });
const indices = (rows) => rows.map((r) => r.index);

test("短暂压到相邻镜头的句子只显示在主镜头，整片保留所有原句", () => {
  const lookup = indexScript([
    line(0, 8920, "前句"), line(8920, 9500, "都在用这种"),
    line(9500, 13440, "遮瑕加校色加丰盈加精华"), line(13440, 15760, "四效合一"),
    line(15760, 16700, "后句"),
  ], [0, 8900, 9400, 15800, 16700]);
  assert.deepEqual(indices(lookup(2, 2)), [1]);
  assert.deepEqual(indices(lookup(3, 3)), [2, 3]);
  assert.deepEqual(indices(lookup(2, 3)), [1, 2, 3]);
  assert.deepEqual(indices(lookup(1, 4)), [0, 1, 2, 3, 4]);
});

test("跨镜语句在组内仅合并一次，同文的不同语句和编辑值保留", () => {
  const lines = [line(0, 2400, "重复"), { ...line(2400, 3000, "重复"), edit: "新文案" }];
  const lookup = indexScript(lines, [0, 1000, 2000, 3000]);
  assert.deepEqual(indices(lookup(1, 1)), [0]);
  assert.deepEqual(indices(lookup(2, 3)), [0, 1]);
  assert.equal(lookup(2, 3)[0].start, 1000);
  assert.equal(lookup(1, 2)[0].end, 2000);
  assert.deepEqual(indices(lookup(1, 3)), [0, 1]);
  assert.equal(lookup(1, 3)[1].line.edit, "新文案");
});

test("无口播镜头留空，整片、镜头组和移动切点后均不混入画面文字", () => {
  const lines = [line(0, 520, "口播"), line(1200, 1400, "对照", "screen"), line(1200, 1400, "实拍", "screen")];
  const lookup = indexScript(lines, [0, 500, 1200, 1400]);
  assert.deepEqual(lookup(2, 2), []);
  assert.deepEqual(lookup(3, 3), []);
  assert.deepEqual(indices(lookup(1, 3)), [0]);
  assert.deepEqual(indexScript(lines, [0, 500, 1400])(2, 2), []);
  assert.equal(lines[1].text, "对照");
});

test("画面文案及歌曲不会干扰真实口播的编辑索引和跨镜去重", () => {
  const lines = [
    { ...line(0, 500, "背景歌"), is_speech: false },
    line(0, 500, "对照", "screen"),
    { ...line(500, 1300, "旁白", "matched"), is_speech: true, edit: "已编辑" },
    line(1300, 2000, "引导语", "confirmed"),
  ];
  const lookup = indexScript(lines, [0, 500, 900, 2000]);
  assert.deepEqual(lookup(1, 1), []);
  assert.deepEqual(indices(lookup(1, 3)), [2, 3]);
  assert.equal(lookup(3, 3)[0].line.edit, "已编辑");
  assert.deepEqual(indexScript(lines.slice(0, 2), [0, 500])(1, 1), []);
});
