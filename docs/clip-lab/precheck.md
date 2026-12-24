# 红脉工坊预审修复

入口在「业务中枢 → 预审修复」，页面路径为 `/clip-lab/precheck`。打开裂变成片预览，点击「送去预审」可按成片编号载入原始导出文件。播放器使用同版预览文件。也可直接拖入本机 MP4，或切到「文案预审」粘贴口播稿。

## 处理流程

1. 视频自动检测口播和画面文字。有同版 SRT 时，可额外导入 UTF-8 字幕参与扫描。导入字幕单独标识，复检只读取修复后实际视频。
2. 在「待处理」中点选命中词，回看片段。「全部片段」可修改未命中规则的识别行。原片坐标以秒计，画面文字采用抽帧估算，生成前核对起止点和遮挡位置。
3. 可改写字幕、模糊整行、借用同一视频的其他画面、静音、替换录音或剪掉片段。相同轨道的修复区间不能重叠。剪切同时影响音画。替换口播使用自行提供并获授权的 WAV 或 MP3，会覆盖该时段的全部原声，超长录音会截断。修改字幕单独作用于画面。没有合成配音或克隆音色。
4. 点击「确认修改」后才进入修复清单。「保留原句」记录人工决定。生成只执行已确认的修改，未处理项可在原片和报告里核对。复检后点击对照行检查实际字幕，必要时返回修改。
5. 下载独立 MP4 和 JSON 报告。原片、裂变任务和素材库不变。离开页面前请下载，修复清单和成片不跨刷新保存。

预审采用词库匹配。未命中不能替代人工复核，也不能保证平台审核结果。内置规则覆盖绝对化效果、医疗功效、极限与排名、收益或结果保证、紧迫性五类。自定义词按用户及品牌、商品编号保存在本机浏览器。本地文件使用单独规则集。文案预审使用当前页面所选规则集。文案建议需要人工校对。

## 运行与边界

- 复用红脉的登录和权限。访问需 `clip_lab:read`。本机上传需另有 `clip_lab:import` 或 `clip_lab:export`，生成需 `clip_lab:export`。每次读取库内成片都检查授权范围、任务状态和文件标记。
- 完整视频经红脉后端本地处理。每次分析或渲染使用独立临时目录，不向第三方发送。无需变更数据库。单次上传上限 512 MB，最长 30 分钟，最长边 4096 像素。一次最多 60 项修改，换画面与换录音合计不超过 12 段，录音总计不超过 32 MB。反向代理请求体和超时仅为预审路径单独设置。
- 需要带 libass、libx264 的 FFmpeg、FFprobe 和中文字体。沿用 `CLIP_FFMPEG`、`CLIP_FFPROBE` 和 `CLIP_WHISPER_ROOT`。Whisper 目录需包含 bin/whisper-cli 和 models/ggml-base.bin。Windows 使用 .exe。将 `CLIP_OCR_PYTHON` 指向装有 opencv-python、NumPy 和 rapidocr_onnxruntime 的 Python。缺少识别组件时会提示对应通道未检测。画面每 0.5 秒抽样一次，长片最多取 240 个时间点。
- 后端在 backend 目录执行 `python -m pytest tests/test_clip_precheck.py`，前端在 frontend 目录执行 `node --test tests/precheck.test.mjs` 和 `npm run build`。

## 来源

按团队内部交接的 [ShotFlow Windows](https://gitee.com/xu-yongquan666/shotflow-windows.git) 版本 `c7ef3f0` 适配。移植 apps/shotflow-4/public 下 content-review-lite.js、review-rules.js、review-focus.js 的风险词、位置和顺序词逻辑，抽帧脚本来自 review-frame-ocr.py。时间线、逐项确认、导出和复检由红脉 React、FastAPI 及既有视频工具实现。未引入星图、千川、浏览器扩展、外部反馈、模型下载器或 ShotFlow 独立服务。
