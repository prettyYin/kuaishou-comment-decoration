# 红脉工坊交接 · 遮瑕液原料库与批量入库

**新会话接手第 7 阶段，当前会话继续第 6 阶段的字幕擦除。** 两边可以并行。第一项交付是让剪辑人员在遮瑕液原料库搜索「单手抹开」，看到一段完整演示，展开看子镜，按原速预览并分别导出。用户无需手动命名、纠错或挑选修复版本。

## 给新会话的启动指令

> 请阅读 `docs/clip-lab/library-handoff.md`，在现有红脉工坊内开发原料库与批量入库。先用隔离的本地样片和模拟的成功任务，跑通《12.4.7》第 3～4 镜对应的组合、单镜、动作检索和重复导出，再扩展整片批量入库。普通镜头读取已发布的去字幕成品。一镜到底和 KOL/KOC 推荐优先复用已有整段原片，保留字幕和原声。入库不调用云端。保留已有工作，先查当前分支和变更，完成后给出页面入口、验证结果和仍待真实媒体联调的项目。

[阶段规划](README.md) · [数据与编号规则](data-and-api.md) · [动作与推荐段案例](recommendation-groups.md) · [本机运行指南](DEVELOPMENT.md) · [验收口径](acceptance.md)

## 先看这一条

打开[《12.4.7》校对页](http://127.0.0.1:15173/clip-lab/review/2?frame=267)。这是同一模特的两个物理镜头，系统已经识别出以下名字。原料库要让这三种取法都可用。

| 取用范围 | 原片帧区间 | 时长 | 页面名称 |
|---|---|---|---|
| 完整演示，默认折叠 | `[267,474)` | 6.90 秒 | 抹黑眼圈_单手抹开_展示美好 |
| 第 3 镜 | `[267,282)` | 0.50 秒 | 抹黑眼圈 |
| 第 4 镜 | `[282,474)` | 6.40 秒 | 单手抹开_展示美好 |

- 搜索「单手抹开」或「展示美好」均能找到这段演示，每个搜索结果中同一组只列一次。展开后能预览和导出第 4 镜。它包含两个动作，尚无可靠的镜内分界，保留整个第 4 镜，不猜动作切点。
- 同片第 17～18 镜也匹配到同名动作组，保留独立的节奏、区间与编号。来自不同成片的相似素材也分别入库。整文件去重仍用现有的商品 ID 与文件摘要。
- 第 16～29 镜是完整的 KOL/KOC 推荐，内部包含第 17～18 镜等演示。组关系允许嵌套，同一子镜可被多个入口引用。推荐段可穿插其他模特，同一个连续动作组须保持模特一致。

## 整段原片优先入库

「一镜到底」与「KOL/KOC推荐」已在镜头列表的「整段素材」中提供预览、原片段下载与单次整段替换导出。**入库时优先读取原片段，保留画面文字和原声**。这两类素材不依赖去字幕任务。推荐段内的动作和子镜仍可通过原片帧区间索引，整段只记一条。旧版 ProPainter 和火山试片仅供回看。

- 用 [clip_originals.ranges](../../backend/app/services/clip_originals.py) 读取当前来源、修订对应的有效区间。来源归档和原帧区间是原始依据。按 `kind="originals"` 的任务快照 `result.segments` 可追溯当时选用的范围，`kind` 分别为 `one_take` 和 `kol`。修改标注后应重新核对有效区间，避免旧快照重新引入已排除的段。
- `GET /api/v1/clip-lab/sources/{id}/originals` 列出当前商品的整段素材。核对 `source_id`、`version`、`start_frame`、`end_frame`、`kind` 和 `ready`。服务端用 `asset_path` 读取按原帧区间导出的 MP4。切点变化后只要原始边界仍有效，同一文件可复用。库中缺失的文件会在本机工作进程重启时补建。
- 声纹分组沿用有效推荐段，忽略 `exclude`。「一镜到底」来自开发者确认的单镜，切点拆入镜内或移动边界后失效。把两类区间的边界都传给动作分组的 `barriers`。
- 普通镜头继续按下文消费去字幕成品。整片去字幕的 `result.protected` 记录跳过的原帧区间，清单中 `keep_original=true` 的镜头随整段保留，不再当成去字幕素材入库。
- 在同品牌、同商品的其他成片中选同类型的整段，按候选的自然时长替换画面和声音。导出使用原始成片，不会改动任一来源。批量随机裂变、持久化引用和引用次数仍留给后续工作。

### 一镜到底的判定与训练边界

- **正式入库**只认当前有效的开发者标注。上传新成片会自动拆镜，当前没有自动写入 `one_take` 的分类器。开发者通过「开发者分组标注」确认完整单镜，`ClipGroupLabel` 记录来源和精确帧区间。前序切点增删只会影响镜号。镜内新增切点或边界偏移都会使该标注对当前版本失效。
- **离线评估**用[本地脚本](../../backend/scripts/clip_one_take_eval.py)按成片隔离样本，比较时长和口播覆盖率。三例全是片尾最长镜头，第一候选都排对了，允许无候选时漏了《12.16.1》第 77 镜。详见[实测结果及补样方式](DEVELOPMENT.md#一镜到底离线评估)。候选不参与入库、整段替换或跳过去字幕。未标注的镜头也不能当成已确认负例。
- **后续接入**时将模型版本、候选区间及判断依据与开发者标签分开保存。自动判定正式启用后，让镜头列表、原片段库、动作组边界与去字幕任务共用同一份生效区间。开发者确认优先，普通剪辑、替换和下载均不更新训练样本。

## 两个会话怎样衔接

| 负责方 | 工作范围 |
|---|---|
| 当前会话 · 字幕擦除 | 负责服务授权、上传、修复、原声合回、耗时费用和试片核对。保留 ProPainter 单镜。继续维护 `clip_volcengine.py`、`clip_clean.py`、`CleanMonitor.tsx`、`VolcSettings.tsx`、`TrialPlayer.tsx`。 |
| 新会话 · 原料库 | 负责读取成功结果、校验来源、建库、命名和编号、检索、预览、导出及批量重试。建议单建 `clip_library` 的模型、服务、路由、页面与测试，减少同时改动同一文件。 |
| 后续阶段 | 生成批量裂变成片时再做局部替换、整段随机替换、成片引用记录。整段替换允许自然时长变化，重导出沿用已选素材。局域网共享、投放分析、音色克隆、文字模板另排。 |

[《12.18.7》第 62 镜](http://127.0.0.1:15173/clip-lab/review/4?frame=4530) 已确认是「一镜到底」。历史火山任务 21 绑定 v5（修订主键 15），当前已确认版本为 v6（主键 38），两版切点一致。去字幕状态按修订查询，v5 的历史任务不会出现在 v6 的 `jobs` 里。开发模式下可从 `trial.reference` 同帧查看历史试片，详见 [RTX 4060 复测记录](DEVELOPMENT.md#rtx-4060-同帧复测)。`trial` 及其 `reference` 均不作为入库来源，第 62 镜使用保留字幕和原声的原片段。普通镜头的整片与组合继续使用隔离样片。**新会话不需要任何云端凭证即可开发。** 不要提交付费任务、修改密钥或恢复旧版对比入口。若后续更换服务，以成功任务的来源、区间、产物和状态为接入依据。

### 普通镜头的去字幕成品如何读取

1. 服务端从 [ClipJob 和 ClipRevision](../../backend/app/models/clip_lab.py) 读取 `kind="mediakit"`、`status="ready"` 的结果。核对 `job.source_id == revision.source_id`，用 `job.revision_id` 查对应修订，区分数据库主键和 `revision.version`。商品、品牌和原文件名取关联的 `ClipSource`。只读状态接口为 `GET /api/v1/clip-lab/sources/{id}/clean`，只列当前修订，响应不含存储路径。不要调用同路径的 POST 来触发入库。
2. 读取 [process 返回值](../../backend/app/services/clip_volcengine.py) 的 `result.root`、`shot`、`engine`、`count`。根目录键只在服务端经 [media_path](../../backend/app/services/clip_lab_storage.py) 解析。任务执行中也会写入 `result`，仅有令牌或远端任务号时还没有成品。
3. **整片**的 `shot` 为 `null`。核对 [package](../../backend/app/services/clip_clean.py) 写入的 `manifest.json` 中的来源、版本、切点与各段区间。分镜文件位于 `clips/<segment.file>`，例如 `clips/clip_00000003.mp4`。整组可按范围取带原声的 `clean.mp4`。无声代理 `preview.mp4` 仅用于预览。
4. **单镜**的 `shot` 从 1 开始，目录中只有 `clean.mp4`，没有整片清单。用 `bounds = [0, *revision.cuts, source.stream_info["frame_count"]]` 得到 `[bounds[shot-1], bounds[shot])`。单镜文件从本地时间零开始，保留原片坐标用于追溯。尚缺成员时只入已有单镜，不能以带字幕的原片补齐整组。
5. **排除误用**。旧 `kind="clean"` 为历史归档，`export` 是带原字幕的试导出，`CleanTrials` 是实验数据。ProPainter 目前仅用于本机试验，`12.18.7-shot62-muted.mp4` 是待处理输入。以上均不作为正式干净原料。真实结果尚未到位时，测试库用合成素材，正式页面保留真实空状态。

帧号从 0 起，区间含头不含尾。实际时长按帧索引的 PTS 与末帧结束时间计算。原片试导出会剔除 1～3 帧残片，当前去字幕打包保留全部镜头。**入库阶段完整保留成功的修复结果**，不做画质淘汰。文件缺失、归属错误、帧数或时间不符属于数据异常，应记录并允许重试。

## 新会话的开发顺序

下列业务规则沿用已确认的产品决策。表名、文件拆分和任务接入方式是建议，尚未实现。

### 1. 先让同一份输入可重复入库

- 用 [现有 FFmpeg 集成测试](../../backend/tests/test_clip_engine.py) 的 `test_mediakit_local_round_trip` 做样板。构造带音轨的成片、已保存切点和包含两镜的完整动作组。在临时数据库分别验证整片清单和单镜文件，不依赖真实账号、联网或某台机器的成片 ID。
- 建议以 `clip_assets` 保存来源修订、种类、帧区间、名称快照和媒体引用（原片段或去字幕成品），以有序关系表记录组及成员，以 `clip_asset_actions` 建动作索引。单镜、同模特动作组、一镜到底、KOL/KOC 推荐段分别有可引用的身份。同一媒体尽量共享文件，动作文件夹通过索引实现。
- 建议按商品、来源、修订、素材类型和精确区间确定唯一性，单独记录处理任务与文件。重复消费同一任务不能增加素材或重新发号。单镜先到、整片后到时复用已入库的同区间子镜，补齐组关系，不静默覆盖已有成品。切点变化后旧引用仍能回放，网页不展示剪辑版本。
- 用后台任务处理批量入库。可先写可重复执行的本地服务，再接成功任务与历史补录。单条失败不回滚其他成功条目。任务重跑、服务重启与两个进程并发都应得到相同记录。不得反向触发擦除。

### 2. 接上已有分组和动作词

- [推荐段逻辑](../../backend/app/api/v1/clip_lab.py) 的 `_recommendations` 处理标签、旧切点和来源权限。只取起止帧仍落在目标修订边界上的有效组，忽略 `exclude`。旧分析要核对 `stale` 和帧区间，不能直接复用旧镜号。无法验证时保留单镜，待重新计算分组后补齐。
- 将有效推荐段和一镜到底的起止帧传入 [material_groups](../../backend/app/services/clip_actions.py) 的 `barriers`。内部返回 `name`、`category` 和带名称的 `children`。公开的 `recommendations.actions` 只有范围。当前算法只为匹配到的动作组保留这些信息，无法覆盖所有独立镜头。未识别素材仍保留，建议归到「未分类」，后续由开发样本补齐。
- 动作按时间用下划线连接，名称省略商品名。相邻重复词只在显示名中压缩。保留实际动作顺序和次数。「展示美好」指使用后的妆效，正脸、侧脸、局部均可。保持本地识别，不接通用大模型。仅开发者维护纠错样本，普通剪辑操作不写入训练集。
- 同一模特连续展示妆效时，请保留所有子镜头。开发者可以用 [display_runs](recommendation-groups.md#开发样本与内部索引) 标注连续的展示画面。内部子镜头的 `distance` 为 `null` 时表示由同组两镜的局部画面特征推断，仍应保留该镜头。
- 首次入库时按「商品 + 完整规范名称」在事务中分配递增编号，详情见[编号规则](data-and-api.md)。显示名不带编号。导出示例为 `抹黑眼圈_单手抹开_展示美好_00000001.mp4`。使用数据库唯一约束和原子计数，重复导出复用编号，删除不补号，跨商品独立计数。

### 3. 交付原料库页面与导出

- 在「剪辑工作台」增加 `/clip-lab/library`，延续现有主题、品牌商品选择和鉴权。页面按动作检索，默认折叠完整组，可展开预览和导出子镜。卡片优先显示动作名、时长、来源成片文件名、裂变成片引用次数。原片校对页的动作分类继续隐藏。
- 只统计成功生成的裂变成片中的实际引用。按输出和放置位置去重，原始爆款出现次数、浏览、预览、入库、试导出、下载和失败任务均不增加计数。裂变功能接通前新素材为 0。
- 口播沿用 [shotScript.ts](../../frontend/src/components/clip-lab/shotScript.ts)。组内按时间合并，同一句跨镜只展示一次。无口播则留空，画面文案单独保留给未来「一镜到底」母版，不混入口播。
- 同品牌和商品授权范围内共享。后端对列表、检索、预览、下载逐一校验权限和商品状态，复用 `clip_lab:read`、`clip_lab:export` 等现有权限及品牌范围。避免通过搜索、计数、猜 ID 或媒体地址泄露其他品牌。新增接口建议放在 `/api/v1/clip-lab/assets` 下。

## 本机核对清单

以下为整段原片功能在 `5072747` 上的本机只读快照。页面的镜号会随切点修订变化，接手时重新读取最新状态。当前三条实片同属品牌 3、商品 1，共 202 个物理镜头。已生成 9 个可用整段原片文件，包含 3 个一镜到底和 6 个推荐段。表内数量只用于核对源数据，入库需逐项检查实际可用的成功成品。

| 本机成片 | 切点版本 / 修订主键 | 镜头 / 动作组 | 核对重点 |
|---|---|---|---|
| [12.4.7](http://127.0.0.1:15173/clip-lab/review/2?frame=267) | v25 / 37 | 63 / 8 | 3～4 和 17～18 同名独立。推荐段 16～29、30～62。一镜到底 63，区间 `[4400,4790)`。 |
| [12.16.1](http://127.0.0.1:15173/clip-lab/review/3) | v1 / 8 | 77 / 9 | 推荐段 15～30、31～76。保留 31 镜引导语及 74～76 镜无口播结尾。一镜到底 77，区间 `[5665,6276)`。 |
| [12.18.7](http://127.0.0.1:15173/clip-lab/review/4?frame=4530) | v6 / 38 | 62 / 10 | 推荐段 11～28 内的 [17～21](http://127.0.0.1:15173/clip-lab/review/4?frame=1660) 是同一动作组，保留 5 镜，组名为「抹黑眼圈_单手抹开_展示美好」。第二段为 29～61。一镜到底 62，区间 `[4443,4901)`。 |

**交付时逐项给出证据**

- [ ] 9 个整段原片按有效区间各入库一次。v5、v6 复用的《12.18.7》第 62 镜文件不重复复制。离线候选不会改变正式素材或触发上传。
- [ ] 空库和无云端凭证均能打开页面。模拟任务只能进入隔离测试库。真实素材联调另行注明。
- [ ] 首例完整组导出 207 帧，子镜分别为 15 和 192 帧。核对首尾画面、原声同步、中文文件名和重开后播放。
- [ ] 同名两组可独立检索、预览和下载。并发入库无重号，跨商品重名互不影响。重复导出不增加引用。
- [ ] 同一来源先入单镜再入整片，没有重复子镜。旧版切点、漏文件、任务中断、权限不足各有测试。无权限用户无法读到原料和下载文件。
- [ ] 回归现有成片库、折叠组、口播稿和 ProPainter 试片。交付本机链接、迁移记录、测试结果、实际入库数量及未完成项。

## 工程入口与协作

- Windows 工作区 `E:\Codex Project\hongmai-studio`，分支 `feature/clip-lab`。[成片库](http://127.0.0.1:15173/clip-lab/sources) · [服务状态](http://127.0.0.1:15173/__clip_lab)。服务未启动时运行 [start_clip_lab.bat](../../start_clip_lab.bat)。已有进程运行时优先复用，避免中断另一个会话的任务。
- 本机 SQLite 在 `backend/data/clip-lab/app.db`，默认媒体根目录为 `E:\HongMaiData`，可用 `CLIP_MEDIA_ROOT` 覆盖。使用 [pytest 隔离数据库](../../backend/tests/conftest.py) 和临时媒体目录做写入测试，迁移先在空库及副本验证。不要将真实数据、媒体、密钥、接入点文件或登录资料加入提交。
- 服务端使用 FastAPI、SQLAlchemy 2 和 Alembic。现有 5 张 `clip_*` 表，尚无 `clip_assets`。当前迁移头 [41d5be98c7a3](../../backend/alembic/versions/41d5be98c7a3_clip_group_labels.py)，新增迁移前复核。注册到 [模型入口](../../backend/app/models/__init__.py) 和 [路由入口](../../backend/app/api/v1/module_routers.py)。新增表须同步 [MySQL 离线建表测试](../../backend/tests/test_challenger_security_db.py) 中的实际表数及断言。
- 前端使用 React、TypeScript 与 Vite。入口见 [App.tsx](../../frontend/src/App.tsx)、[Layout.tsx](../../frontend/src/components/Layout.tsx)、[成片库](../../frontend/src/pages/ClipSourcesPage.tsx) 和 [API 客户端](../../frontend/src/lib/clipLab.ts)。若新增直达路径，检查 [登录后跳转](../../frontend/src/pages/LoginPage.tsx)。
- 两个会话共用工作区时先检查 `git status -sb`。对 [后台任务](../../backend/app/clip_worker.py) 等共享文件做局部修改，逐项检查暂存差异，只提交本会话的修改。沿用 Q81 本地阶段提交约定，不推送远端。

在仓库根目录运行以下 PowerShell 命令回归。整段原片、离线评估和试片播放器的回归范围包含 79 项后端和 4 项前端测试。自动化测试中的火山接口使用模拟响应。新增原料库测试需一并执行。构建输出放在独立目录，避免覆盖正在运行的站点。

```powershell
git status -sb
$env:Path = "E:\Environment\Nodejs;E:\Environment\ffmpeg\bin;" + $env:Path
node --experimental-strip-types --test frontend/tests/shotScript.test.mjs
Push-Location backend
try {
    .\.venv\Scripts\python.exe -m pytest -q tests/test_clip_clean.py tests/test_clip_script.py tests/test_clip_actions.py tests/test_clip_one_take_eval.py tests/test_clip_groups.py tests/test_clip_lab.py tests/test_clip_engine.py tests/test_challenger_security_db.py::test_mysql8_ddl_offline_compilation_all_tables
} finally {
    Pop-Location
}
Push-Location frontend
try {
    npm.cmd run build -- --outDir ../backend/data/clip-lab/build-library
} finally {
    Pop-Location
}
```
