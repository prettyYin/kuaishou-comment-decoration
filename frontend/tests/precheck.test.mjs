import {test} from "node:test";
import assert from "node:assert/strict";
import {scan, suggest, parseSrt, builtin} from "../src/lib/precheckRules.ts";

test("保留原五类词库，按画面和口播匹配中英文百分号及重复命中", () => {
  assert.equal(new Set(builtin.map(x => x.label)).size,5);
  const text = "100％保证有效，100%！";
  const hits = scan(text,"voice");
  assert.deepEqual(hits.map(x => [x.start,x.end]), [[0,4],[4,8],[9,13]]);
  assert.equal(suggest(text,hits),"在实际使用中实际效果因人而异，在实际使用中！");
  assert.equal(scan("使用体验因人而异","subtitle").length,0);
});

test("区分顺序、跨片段操作与排名", () => {
  for (const text of ["第一步，点涂", "第一次使用", "第一，取适量"]) assert.equal(scan(text,"voice").length,0);
  assert.equal(scan("第一","subtitle",[],"先取一支").length,0);
  assert.equal(scan("销量第一","voice").length,1);
  assert.equal(scan("全网第一款","voice").length,1);
});

test("商品词仅作用于指定来源，同位置使用自定义替换，重叠时长词优先", () => {
  const rule = {source:"subtitle",word:"最好",replacement:"试用",level:"high",label:"商品",suggestion:""};
  const rules = [rule, {...rule,word:"最好用",replacement:"日常用"}];
  assert.equal(suggest("最好用",scan("最好用","subtitle",rules)),"日常用");
  assert.equal(suggest("最好",scan("最好","subtitle",rules)),"试用");
  assert.equal(suggest("最好",scan("最好","voice",rules)),"值得关注");
});

test("同版 SRT 支持多行和毫秒，拒绝错版、无效或倒置时间", () => {
  assert.deepEqual(parseSrt("1\r\n00:00:00,500 --> 00:00:01,200\r\n第一步\r\n点涂",2),
    [{source:"subtitle",start:.5,end:1.2,text:"第一步\r\n点涂"}]);
  for (const raw of ["坏数据","00:00:01,200 --> 00:00:01,000\n坏","00:00:01,200 --> 00:00:03,000\n越界"])
    assert.throws(() => parseSrt(raw,2));
});
