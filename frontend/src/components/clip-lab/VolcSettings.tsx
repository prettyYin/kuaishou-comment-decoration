import { useEffect, useState } from "react";
import { CheckCircle2, ExternalLink, KeyRound, LoaderCircle, ShieldCheck, Trash2 } from "lucide-react";
import { Modal } from "@/components/Modal";
import { clipApi, type VolcKeyStatus, type VolcService } from "@/lib/clipLab";

const primary = "theme-btn-primary text-sm font-medium rounded-xl px-4 py-2 inline-flex gap-2 items-center justify-center disabled:opacity-50";
const secondary = "theme-btn-secondary text-sm rounded-xl px-4 py-2";

function KeyForm({ service, finish }: { service: VolcService; finish: () => void }) {
  const media = service === "mediakit";
  const [state, setState] = useState<VolcKeyStatus>();
  const [key, setKey] = useState("");
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [pending, setPending] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let current = true;
    clipApi.volcStatus(service).then(s => { if (current) setState(s); })
      .catch(() => { if (current) setError("无法读取本机配置"); });
    return () => { current = false; };
  }, [service, attempt]);

  async function save(clear: boolean) {
    setPending(true);
    setError("");
    setSuccess("");
    try {
      const next = await (clear ? clipApi.volcClear(service) : clipApi.volcVerify(service, key.trim() || undefined));
      setState(next);
      setSuccess(clear ? "已移除本机密钥" : media
        ? "上传权限已验证，密钥已保存。尚未提交去字幕任务。"
        : "方舟验证成功，密钥已单独保存。去字幕仍需配置 AI MediaKit。");
    } catch (e) {
      setError(e instanceof Error ? e.message : "验证失败，请重试");
    } finally {
      setKey("");
      setConfirmClear(false);
      setPending(false);
    }
  }

  const name = media ? "AI MediaKit" : "火山方舟";
  return <form className="space-y-4" autoComplete="off" onSubmit={e => {
    e.preventDefault();
    if (!pending && state && (state.configured || key.trim())) void save(false);
  }}>
    {media ? <div className="text-sm leading-6 space-y-2">
      <p><a className="theme-text-accent font-medium inline-flex items-center gap-1" target="_blank" rel="noreferrer"
        href="https://console.volcengine.com/imp/ai-mediakit/settings">打开 AI MediaKit 控制台 <ExternalLink size={13} /></a></p>
      <p>在「API Key 管理」中创建并复制密钥，粘贴到下方。也可使用已授权 MediaKit 的 IAM 通用密钥。</p>
      <p className="text-xs theme-text-muted">方舟专用 Key 仅用于方舟服务。Doubao-Seed-2.0-Lite 只输出文本，无法直接导出去字幕视频。</p>
    </div> : <div className="text-sm leading-6 space-y-2">
      <p>此处仅验证方舟密钥能否读取模型列表，不调用模型，不会用于视频擦除。</p>
      <p className="text-xs theme-text-muted">如需去字幕，请切回「AI MediaKit」配置专用密钥。两项配置互相独立。</p>
    </div>}
    <div className="space-y-2">
      <label htmlFor="volc-key" className="flex gap-2 items-center text-sm font-medium">
        <KeyRound size={15} /> {name} API Key
        {state && <span className={"ml-auto text-xs " + (state.configured ? "text-emerald-500" : "theme-text-muted")}>
          {state.configured ? "已加密保存" : "未配置"}</span>}
      </label>
      <input type="password" id="volc-key" className="theme-input h-11 px-3 rounded-xl w-full text-sm"
        autoComplete="new-password" spellCheck={false} value={key} disabled={pending || !state || confirmClear}
        placeholder={state?.configured ? "留空可重新验证，输入新密钥可替换" : "粘贴 " + name + " API Key"}
        onChange={e => { setKey(e.target.value); setError(""); setSuccess(""); }} />
      <div className="text-xs theme-text-muted flex gap-2 items-start leading-5">
        <ShieldCheck size={15} className="mt-0.5 shrink-0" />
        <span>密钥加密保存在本机服务端，保存后不回显。{media ? "验证只申请上传地址，不上传视频。实际擦除按火山引擎规则计费。" : "仅向方舟官方接口验证。"}</span>
      </div>
      {state?.verified_at && <p className="text-xs theme-text-muted">上次验证于 {new Date(state.verified_at).toLocaleString("zh-CN")}
        {!media && (state.seed_visible ? " · 账号可见 Seed 2.0 Lite" : " · 列表未显示 Seed 2.0 Lite")}</p>}
    </div>
    {error && <p role="alert" className="text-rose-500 text-sm">{error}
      {!state && <button className="underline ml-2" type="button" onClick={() => { setError(""); setAttempt(n => n+1); }}>重试</button>}</p>}
    {success && <p role="status" className="text-sm text-emerald-500 flex items-start gap-1.5">
      <CheckCircle2 size={16} className="mt-0.5 shrink-0" />{success}</p>}
    {confirmClear ? <div className="flex flex-wrap gap-2 items-center text-sm">
      <span className="mr-auto">移除本机的{name}密钥？</span>
      <button type="button" className={secondary} disabled={pending} onClick={() => setConfirmClear(false)}>取消</button>
      <button type="button" className={primary} disabled={pending} onClick={() => void save(true)}>确认移除</button>
    </div> : <div className="flex flex-wrap gap-2 items-center justify-end">
      {state?.configured && <button type="button" disabled={pending} className="mr-auto inline-flex items-center gap-1 text-xs theme-text-muted"
        onClick={() => setConfirmClear(true)}><Trash2 size={14} />移除密钥</button>}
      <button type="button" disabled={pending} className={secondary} onClick={finish}>{state?.configured ? "完成" : "关闭"}</button>
      <button type="submit" className={primary} disabled={pending || !state || (!state.configured && !key.trim())}>
        {pending && <LoaderCircle className="animate-spin" size={14} />}
        {pending ? "正在验证" : key.trim() || !state?.configured ? "验证并保存" : "重新验证"}</button>
    </div>}
  </form>;
}

export function VolcSettings({ onClose }: { onClose: () => void }) {
  const [service, setService] = useState<VolcService>("mediakit");
  return <Modal open title="火山引擎去字幕配置" onClose={onClose}>
    <div className="flex mb-5 gap-1 rounded-xl p-1 bg-[var(--surface)] border border-[var(--border-subtle)]">
      {(["mediakit", "ark"] as const).map(item =>
        <button key={item} type="button" aria-pressed={service === item} onClick={() => setService(item)}
          className={"flex-1 rounded-lg text-sm py-2 " + (service === item
            ? "bg-[var(--bg-primary)] theme-text-accent shadow-sm font-medium" : "theme-text-muted")}>
          {item === "mediakit" ? "AI MediaKit · 去字幕" : "方舟 · 仅验证"}</button>)}
    </div>
    <KeyForm service={service} key={service} finish={onClose} />
  </Modal>;
}
