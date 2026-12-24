// ShotFlow 4.2.0 (c7ef3f0), content-review-lite.js, review-rules.js and review-focus.js.
export type Source = "voice" | "subtitle";
export type Rule = {
  word: string;
  level: "high" | "medium";
  label: string;
  suggestion: string;
  replacement: string;
  source: Source | "both";
};
export type Hit = Rule & { start: number; end: number };

function group(level: Rule["level"], label: string, suggestion: string, replacements: Record<string, string>): Rule[] {
  return Object.entries(replacements).map(([word, replacement]) =>
    ({ word, replacement, level, label, suggestion, source: "both" }));
}

export const builtin = [
  ...group("high", "绝对化效果承诺", "避免绝对承诺，改为客观描述使用场景和可能感受。", {
    "百分百": "在日常使用中", "100%": "在实际使用中", "立刻见效": "使用体验因人而异",
    "立即见效": "使用体验因人而异", "永久": "持续", "彻底解决": "帮助改善", "根治": "帮助改善", "绝对有效": "实际感受因人而异",
  }),
  ...group("high", "医疗功效表达", "去除医疗功效暗示，使用经资料支持的产品功能描述。", {
    "治疗": "日常护理", "治愈": "帮助改善", "消炎": "舒缓护理", "抗癌": "健康护理", "药到病除": "使用体验因人而异", "修复疾病": "日常养护",
  }),
  ...group("medium", "极限与排名表达", "改为中性的产品特点表达。保留排名时需补充可验证依据。", {
    "第一": "更受关注", "最好": "值得关注", "最强": "表现突出", "顶级": "高品质", "全网最低": "当前优惠价", "独家": "特色",
  }),
  ...group("medium", "收益或结果保证", "删除结果保证，并明确实际结果可能因人而异。", {
    "保证有效": "实际效果因人而异", "保证赚钱": "收益情况因人而异", "稳赚": "存在差异", "无效退款": "具体以活动规则为准", "一定可以": "可以尝试",
  }),
  ...group("medium", "紧迫性表达", "仅保留真实、可核验的活动时间与库存信息。", {
    "最后一天": "活动期间", "仅限今天": "当前活动期间", "马上抢": "按需选择", "错过不再有": "具体以库存和活动规则为准",
  }),
];

const clean = (s: string) => s.normalize("NFKC").replace(/[\s\p{P}\p{S}]/gu, "");
function isOrder(text: string, pos: number, context: string) {
  const before = clean(text.slice(Math.max(0, pos - 10), pos));
  const after = clean(text.slice(pos + 2));
  if (/(?:销售|销量|行业|排名|排在|第一名|排名第|全国|全网|稳居|口碑|排行|全球|市场|位列|品牌|人气|平台|世界|爆款|全市|全省|全店|类目|第几|拿到|获得|排行第|做到|排名是)$/.test(before)
      || /^(?:名|品牌|销量|热销|畅销|好用|地位|人气|推荐|宝座)/.test(after)) return false;
  if (/^(?:步|条|项|章|段|页|个|次|天|点|种|部分|遍|层|组|款|件|阶段|道|句|回|只|位|瓶|支|轮|眼看|印象)/.test(after)) return true;
  const cue = /^(?:化妆|上妆|先|我们|你要|一定要|记得|别忘|不要|要把|要用|学会|选好|看一下|拿出|准备|使用|用手|涂抹|涂在|把这|取适量|选对|选色|洗脸|洁面|遮黑眼圈|眼下|底妆|打底|护肤)/;
  return cue.test(after || clean(context));
}

export function scan(text: string, source: Source, custom: Rule[] = [], context = "") {
  const normalized = text.replaceAll("％", "%");
  const hits: Hit[] = [];
  const seen = new Set<string>();
  for (const rule of [...custom, ...builtin]) {
    if (!rule.word || (rule.source !== "both" && rule.source !== source)) continue;
    const word = rule.word.replaceAll("％", "%");
    for (let start = normalized.indexOf(word); start !== -1; start = normalized.indexOf(word, start + word.length)) {
      if (word === "第一" && builtin.includes(rule) && isOrder(text, start, context)) continue;
      const key = start + ":" + word.length;
      if (seen.has(key)) continue;
      seen.add(key);
      hits.push({ ...rule, start, end: start + word.length });
    }
  }
  return hits.sort((a, b) => a.start - b.start || b.end - a.end);
}

// Only replace the longest leftmost match. Keep all matches for the evidence report.
export function suggest(text: string, hits: Hit[]) {
  let pos = 0, result = "";
  for (const h of hits) {
    if (h.start < pos) continue;
    result += text.slice(pos, h.start) + (h.replacement || text.slice(h.start, h.end));
    pos = h.end;
  }
  return result + text.slice(pos);
}

export type Cue = {
  start: number; end: number; text: string; source: Source;
  confidence?: number;
  box?: { x: number; y: number; width: number; height: number };
};

export function parseSrt(srt: string, duration: number): Cue[] {
  const seconds = (stamp: string) => stamp.replace(",", ".").split(":").reduce((n, v) => n*60 + Number(v), 0);
  const cues: Cue[] = [];
  for (const block of srt.trim().split(/\r?\n\s*\r?\n/)) {
    const match = block.match(/^(?:\d+\s+)?(\d+:\d\d:\d\d[,.]\d{1,3})\s*-->\s*(\d+:\d\d:\d\d[,.]\d{1,3})\s*\r?\n([\s\S]+)$/);
    if (!match) throw Error("无法读取时间轴，请选择 UTF-8 编码的 SRT 字幕");
    const start = seconds(match[1]), end = seconds(match[2]);
    if (start >= duration || end <= start || end > duration + .1) throw Error("字幕时间不在视频范围内，请核对是否为同版字幕");
    cues.push({ start, end: Math.min(end, duration), text: match[3].trim(), source: "subtitle" });
  }
  return cues;
}
