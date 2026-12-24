import { useMemo, useState } from "react";
import { ArrowRight, Check, Copy, Download, ScanText, Sparkles, Trash2 } from "lucide-react";
import { Modal } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { builtin, scan, suggest, type Rule } from "@/lib/precheckRules";
import { report } from "@/lib/precheck";
import { Highlight } from "./EditPanel";

export function RuleDialog({rules, update, close, scope}: {
  rules: Rule[]; update: (items: Rule[]) => void; close: () => void; scope: string;
}) {
  const [word,setWord] = useState(""), [replacement,setReplacement] = useState("");
  const [source,setSource] = useState<Rule["source"]>("both");
  const [level,setLevel] = useState<Rule["level"]>("medium");
  const labels = {both:"口播和画面", voice:"仅口播", subtitle:"仅画面"};
  return <Modal open onClose={close} title="预审规则" subtitle={scope + " · 自定义规则保存在当前账号的本机浏览器"}>
    <div className="precheck space-y-4">
      <form className="space-y-3" onSubmit={e => {
        e.preventDefault();
        if (!word.trim()) return;
        const item = {word:word.trim(), replacement:replacement.trim(), level, source,
          label:"自定义规则", suggestion:"请核对商品资料和适用范围，确认这处用语。"};
        update([item,...rules.filter(r => r.word!==item.word || r.source!==source)]);
        setWord(""); setReplacement("");
      }}>
        <div className="grid grid-cols-2 gap-2">
          <input className="theme-input" aria-label="风险词" placeholder="风险词" required maxLength={40} value={word} onChange={e => setWord(e.target.value)}/>
          <input className="theme-input" aria-label="替换建议" placeholder="替换建议（可选）" maxLength={80} value={replacement} onChange={e => setReplacement(e.target.value)}/>
        </div>
        <div className="flex gap-2 flex-wrap">
          <select className="theme-select" aria-label="检测来源" value={source} onChange={e => setSource(e.target.value as Rule["source"])}>
            {Object.entries(labels).map(([k,v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <select className="theme-select" aria-label="风险等级" value={level} onChange={e => setLevel(e.target.value as Rule["level"])}>
            <option value="medium">中风险</option><option value="high">高风险</option>
          </select>
          <button className="ml-auto pc-btn theme-btn-primary" disabled={!word.trim() || rules.length>=100}>添加规则</button>
        </div>
      </form>
      {rules.map((r,i) => <div className="flex items-center gap-3 text-sm" key={i}>
        <span className="break-all">{r.word} {r.replacement && "→ " + r.replacement}</span>
        <span className="text-xs theme-text-muted ml-auto shrink-0">{labels[r.source]} · {r.level==="high"?"高":"中"}风险</span>
        <button title="删除" onClick={() => update(rules.filter(v => r!==v))}><Trash2 size={15}/></button>
      </div>)}
      <h4 className="font-semibold">内置规则 · {builtin.length} 个风险词</h4>
      {[...new Set(builtin.map(r => r.label))].map(label => <div key={label} className="text-sm">
        {label}<p className="text-xs theme-text-muted mt-1 leading-5">{builtin.filter(r => r.label===label).map(r => r.word).join("、")}</p>
      </div>)}
    </div>
  </Modal>;
}

export function ScriptCheck({rules}: { rules: Rule[] }) {
  const [text,setText] = useState("");
  const [approved,setApproved] = useState<string>();
  const {showToast} = useToast();
  const hits = useMemo(() => scan(text,"voice",rules),[text,rules]);
  const result = useMemo(() => scan(approved ?? text,"voice",rules),[text,approved,rules]);
  return <div className="grid gap-5 md:grid-cols-2">
    <section className="glass-panel rounded-2xl p-5 space-y-4">
      <h2 className="flex gap-2 items-center"><ScanText size={18}/>口播文案</h2>
      <textarea className="theme-input w-full" rows={9} placeholder="粘贴待预审的口播稿…" maxLength={20000} value={text}
        onChange={e => {setText(e.target.value); setApproved(undefined);}} />
      <div className="flex gap-2 items-center flex-wrap">
        <span className="text-sm theme-text-muted mr-auto">命中 {hits.length} 处</span>
        <button className="pc-btn theme-btn-primary" disabled={!text.trim()} onClick={() => setApproved(suggest(text,hits))}>
          <Sparkles size={15}/>{approved == null ? "生成建议稿" : "重新生成建议稿"}</button>
      </div>
      <div className="max-h-64 overflow-auto space-y-3">{[...new Map(hits.map(h=>[h.word,h])).values()].map(h =>
        <div key={h.word} className="text-sm">
          <span className={"pc-tag mr-2 " + (h.level==="high" ? "badge-rose" : "badge-amber")}>{h.label}</span>
          {h.word}{h.replacement && <><ArrowRight className="inline mx-2" size={14}/>{h.replacement}</>}
          <p className="theme-text-muted mt-1 text-xs">{h.suggestion}</p>
        </div>)}</div>
    </section>
    <section className="glass-panel rounded-2xl p-5 space-y-4">
      <h2 className="flex gap-2 items-center"><Check size={18}/>确认稿</h2>
      <textarea className="theme-input w-full" rows={9} placeholder="生成建议稿后，在这里逐句核对和修改…" value={approved ?? ""}
        maxLength={30000} onChange={e => setApproved(e.target.value)}/>
      <div className="flex items-center gap-2 flex-wrap">
        <button className="pc-btn theme-btn-secondary" disabled={!text.trim()} onClick={() => report({text,hits,approved,remaining:result},"口播文案")}>
          <Download size={15}/>导出报告</button>
        <button className="pc-btn theme-btn-primary" disabled={!approved?.trim()} onClick={async () => {
          try { await navigator.clipboard.writeText(approved!); showToast("已复制确认稿","success"); }
          catch { showToast("无法访问剪贴板，请手动复制","error"); }
        }}><Copy size={15}/>复制确认稿</button>
      </div>
      {text && <div className="text-sm">
        <p className="text-xs theme-text-muted mb-2">{approved == null ? "原文" : "确认稿"}命中 {result.length} 处，仍需人工确认。</p>
        <div className="leading-7 whitespace-pre-wrap max-h-64 overflow-auto break-all"><Highlight text={approved ?? text} hits={result}/></div>
      </div>}
    </section>
  </div>;
}
