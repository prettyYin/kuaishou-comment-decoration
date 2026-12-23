# 拆片实验台 · 数据与接口设计

[返回设计总览](README.md)　｜　[查看标注样例](example.json)　｜　[原料库决策 Q1～Q119](library-decisions.md)

## 原片与原料分别导入

- [迁移 e073bb971c48](../../backend/alembic/versions/e073bb971c48_clip_import_destination.py) 为上传和来源增加 `destination`。创建上传时传 `benchmark`（默认，对标视频）或 `material`（原料视频）。同一商品在各自库内按文件摘要去重，跨库独立保存切点，同文件不可作为自己的替换来源。历史来源保留 `legacy`，继续使用原有媒体、标注和编号。
- `GET /api/v1/clip-lab/assets/imports` 支持商品、品牌、批次和分页。每行的 `stage` 为 `analysis` 或 `catalog`。切割失败用 `source_id` 重试分析，入库失败用记录 `id` 重试入库。切割成功即允许有权用户按 `source_id` 校对整条原料视频。
- 原料导入者可保存自己的切点，有标注权限的用户可在授权品牌范围内校对。开发者分组标注仍沿用原有权限。切点保存沿用版本冲突检查，旧版本任务不能覆盖新结果。新原料使用本机 OCR 和 ProPainter，原片库新上传不进入原料扫描队列。

下表均为新增设计。按照原站 [模型基类](https://github.com/prettyYin/kuaishou-comment-decoration/blob/b06e1bbe7fa159d35dd3bbd1587f6396613d248e/backend/app/models/base.py) 使用 SQLAlchemy 2 的 `Mapped` 和 `mapped_column`、跨库 `BigIntPK` 与 `BigIntType`、UTC 时间戳、显式外键名及 `MYSQL_TABLE_ARGS`。可归档业务对象采用 `SoftDeleteMixin`，计数器与不可变标注记录保留。用 Alembic 引入增量迁移，并在 [模型入口](https://github.com/prettyYin/kuaishou-comment-decoration/blob/b06e1bbe7fa159d35dd3bbd1587f6396613d248e/backend/app/models/__init__.py) 注册。实际开发前重新核对上游迁移链。先用 SQLite 空库和已有数据副本测试，再在 MySQL 验证。主键仅用于内部关联。

## 1　原片和标注

数据沿两条线组织。原片对应多次检测运行及开发者校正记录。原料引用确认后的区间，获得独立身份。撤回或重跑检测不会清空原料。

| 表 | 关键字段 | 规则 |
|---|---|---|
| `clip_sources` | id, brand_id, spu_id, created_by, original_name, content_sha256, storage_key, stream_info, frame_count, frame_index_key | 一份原始成片。同一商品库内以 `(spu_id, content_sha256)` 唯一。同文件改名仍回显，内容不同的成片各自保留。 |
| `clip_import_batches`、`clip_import_items` | batch_id, spu_id, created_by, item_no, selected_name, source_id, status, error_code | 导入批次与逐条结果。批内序号唯一。重复项指向同一源片，原文件名与本次选取的名称分开，失败项可单独重试。 |
| `clip_jobs` | id, source_id, kind, status, progress, request_key, params, tool_versions, lease_until, attempt, result_key, error_code | `(source_id, request_key)` 唯一，重试幂等。索引 `(status, created_at)`。记录模型、解码工具和参数版本。 |
| `clip_revisions` | id, source_id, job_id, parent_id, kind, state, lock_version, created_by, confirmed_by | 区分算法输出、开发草稿和冻结答案。冻结后只读，新修正从旧记录派生。校正历史仅供开发和恢复，不作为原料的剪辑版本展示。 |
| `clip_confirmations` | source_id, scope, revision_id, confirmed_by, confirmed_at | 每条成片的切点、动作、镜头组分别指向已冻结的结果。`(source_id, scope)` 唯一，未确认项没有指针。 |
| `clip_segments` | id, revision_id, ordinal, kind, start_frame, end_frame, usable_start, usable_end, excluded_from_output, reason, confidence | 原镜头和转场按顺序覆盖原片。唯一 `(revision_id, ordinal)`。可用区间只在本段范围内缩短。独立的 1～3 帧残片保留源区间，标记整段排除并记录原因。 |
| `clip_actions` | id, spu_id, standard_name, parent_id, active, aliases | 词库由开发人员维护。产品内标准名称唯一。历史别名可映射到固定动作 ID，失效词不破坏旧标注。 |
| `clip_action_spans` | id, revision_id, action_id, start_frame, end_frame, ordinal, confidence, origin, label_snapshot | 一个镜头允许多动作，一个动作也可跨镜。按开始帧、序号稳定排序。索引 `(revision_id, start_frame)`。 |
| `clip_groups` | id, revision_id, parent_id, kind, start_frame, end_frame, subject_key, continuity_status | 同一原片上的连续区间。允许嵌套，子组包含于父组，禁止循环。动作组要求同一模特。推荐段可包含不同模特的演示组和单镜，推荐人标签只属于推荐段及其对应出镜，不能传给全部子镜头。 |
| `clip_annotations` | id, revision_id, operation, target_key, before_json, after_json, created_by, created_at | 移动切点、删误切、组合、改词作为不同事件。开发环境专用。训练只取显式确认的数据。 |

确认时核对答案与源片归属，冻结当前草稿的快照，只更新所选项目的指针。后续编辑从该快照派生草稿。若某处修改影响已确认的其他项目，记录复查区间，保留原答案。评估时固定当次读取的分项答案 ID。归档时禁止沿外键级联删除有引用的源片。软删除与同文件重传冲突时，仅在有权限并完成恢复后重新启用原记录。

第七阶段在最初的 5 张剪辑表基础上增加 9 张[原料库表](../../backend/app/models/clip_library.py)，详见[基础迁移](../../backend/alembic/versions/b942a1d3e781_clip_library.py)和[多组检索迁移](../../backend/alembic/versions/c3718ae021fb_clip_asset_groups.py)。第八阶段增加[裂变引用表](../../backend/alembic/versions/da439c7af862_clip_output_usages.py)。文稿独立表和数据集留待后续阶段。现有口播仍从成片文稿读取。

| 对象 | 设计 |
|---|---|
| `clip_library_imports` | 每个修订一条入库记录，汇总历史与新发布的有效文件。输入指纹、租约及领取次数用于重复扫描、恢复和拒绝过期提交。 |
| `clip_library_media` | 按存储键复用已经校验的文件，记录来源、可选成品任务、原片帧区间及文件状态。 |
| `clip_assets` | 来源键包含商品、成片、修订、类型、原片标记及有效区间。整段原片跨修订复用，以原帧区间为准。保存完整名称、短名、名称键及有序切片，每个切片指向一个媒体 ID 和原片半开区间。旧条目退出列表后仍可按 ID 在授权范围内回放。 |
| `clip_asset_members`、`clip_asset_search_terms` | 直接成员按位置引用，整组经卖点组连接单镜。检索词向上聚合，卖点只标在对应子组及外层整组。 |
| 爆款美好妆造 | `source_id` 指上传的成片，`origin_key` 指该商品内已确认的创作者原片，`family_key` 指画面样式。同一原片可跨场景、跨成片多次取用，按 `(spu_id, origin_key)` 建非唯一索引。候选关系 `origin_candidates` 单独保存。同源和同类相对于替换目标计算。原料仍需独立的稳定来源键。 |
| `clip_asset_actions` | 原料与动作多对多，保存顺序和命中区间。通过动作查询实现虚拟文件夹，同一素材在同一文件夹只列一次。 |
| `clip_asset_groups` | 按原料 ID 和组名去重，迁移时回填主类。多分类共用编号和媒体。`clip_assets.profile` 存储已确认用途、口播约束、动作段及避重区间，核对依据仅限内部。 |
| `clip_name_counters` 和 `clip_name_allocations` | 按完整动作名计数。编号分配历史与原料主键分开，详见下文。 |
| `clip_transcripts` | 以源片音频时间戳记录台词，区分人声和画面文案。成片、组和动作按时间交集读取，不为断句移动视觉切点。 |
| `clip_dataset_members` | 记录数据集、冻结答案 ID、同源分组、训练或验收用途。禁止同源素材跨越同一次训练与验收。 |
| `clip_output_usages` | 成功合成、校验并正式导出后登记。主键为 output_id（remix 任务 ID）与 start_frame（目标原片位置），按 asset_id 统计。开发对照、预览、失败和重复下载不增加引用。 |

### 清洗单镜发布记录

当前复用 `clip_jobs`、`clip_library_media` 和 `clip_assets`。独立批处理只发布校验通过的 `kind=library_clean`、`status=ready` 结果。工作进程只读已发布记录，前台仍用原料接口，不走擦除任务接口。

- `result.schema=1`。核对来源 ID、修订主键、`source_hash`、从 1 开始的 `shot` 和原帧半开区间 `[start,end)`。只接收能精确对上物理切点、`checked=true` 且文件状态 `stamp` 一致的单镜。`root` 是媒体根目录下的相对键，成品为 `Clean/{source_id}/v{version}/{批次内唯一目录}/clean.mp4`。不向前端返回路径或凭证。
- `edition=silent` 为普通单镜，`keep_audio` 为未分类单镜，原片无音轨时不补音。只允许静音版参与普通正式替换。旧的原片段和新成品各有媒体 ID，原料来源键沿用原始身份，`original` 和 `slices` 同事务切换。组合按帧区间引用就绪文件，整段保留版始终引用其原文件。不能用短组或带字幕原片补齐缺失的干净组合。
- 可通过 [clip_library_clean](../../backend/scripts/clip_library_clean.py) 检查剩余镜头。尚未发布的清洗进度及复核信息在本机批处理日志中，与网站的入库进度分开。入库异常或已发布文件丢失时，受影响的原料不能作为正式干净候选。原文件仍可按原版查看。

### 下阶段需要表达的数据关系

以下为[原料库交接](library-handoff.md#建议开发顺序与验收)要求，尚未确定新增表或接口。先核对现有模型和迁移，再设计增量改动。

- **素材与文件版本**　Q52～Q66、Q73～Q74 要求同一来源区间可有原版、去字留声版或去字无音轨版。原料 ID、动作编号、文件版本分开管理。精确记录来源修订、帧区间、音轨策略、质检结果、当前可用版本和历史引用。组合按所需区间引用，完整推荐始终读原版。
- **人物与原拍**　Q96～Q101 的人物编号独立于素材编号、成片 ID 和妆造创作者原片键。初见未署名不建人物编号，后续确认再关联历史出镜。保留段落级身份与子镜实际模特的区别。
- **替换计划与批次**　Q103、Q113～Q119 需要同时表示原片位置、输出时钟、已锁定范围、候选媒体版本、实际取用区间和逐条结果。沿用正式引用的幂等语义，父段替换与其内部位置互斥，失败或零变化不得占用成功数量。

## 2　Q52、Q64 的同名编号

**已经确定**　每个商品原料库中的每个完整动作名称独立从 1 递增。原料卡片使用短名 `display_name`，导出按完整动作名 `name` 追加八位十进制编号。相邻重复词在完整动作名中压缩，原动作记录不丢失。短名与检索词变化不触发重新发号。组合、单动作分别使用各自完整名称。详见[原料库命名与替换检索](library-handoff.md#原料库命名与替换检索)。

| 写入顺序 | 所属商品 | 预期导出名 |
|---|---|---|
| 1 | 遮瑕液 | `旋转出料_00000001.mp4` |
| 2 | 遮瑕液 | `抹黑眼圈_00000001.mp4` |
| 3 | 遮瑕液 | `旋转出料_00000002.mp4` |
| 4 | 遮瑕液 | `旋转出料_抹黑眼圈_00000001.mp4` |
| 再次导出第 1 条 | 遮瑕液 | `旋转出料_00000001.mp4` |
| 另一商品的第 1 条 | 粉底液 | `旋转出料_00000001.mp4` |

1. 根据时间顺序和动作名称快照计算完整动作名。生成适合文件系统的规范名称，统一字符形式、大小写与空白，处理非法字符和保留名。对最终文件名前缀计算稳定键，避免清洗后同名冲突。原始完整动作名与显示短名分别保留。
2. 在首次正式入库的短事务中分配编号。计数表唯一键为 `(spu_id, name_key)`。SQLite 用原子更新，MySQL 用原子更新或行锁。初次插入冲突时重试。禁止用条数加一，也不在浏览器发号。
3. 分配表唯一键为 `(spu_id, name_key, serial)` 及 `(asset_id, name_key)`。同时保存规范名称快照。重复入库请求返回原分配。并发冲突回滚整个短事务，禁止同名覆盖。内部媒体路径仅用稳定 ID。
4. 删除后不重用号码。确认改名后在新名称下取号，原名原号保留。若改回原名可取回原号。批量从多个商品导出时按商品分目录，写入目标已有文件时检查归属，禁止静默覆盖。

## 3　视频文件与逐帧定位

- 原站 [Nginx](https://github.com/prettyYin/kuaishou-comment-decoration/blob/b06e1bbe7fa159d35dd3bbd1587f6396613d248e/deploy/nginx.conf#L7-L21) 默认限制请求体 10 MB，[审计中间件](https://github.com/prettyYin/kuaishou-comment-decoration/blob/b06e1bbe7fa159d35dd3bbd1587f6396613d248e/backend/app/core/audit.py#L515-L545) 对 multipart 只取摘要。建议单文件切成 4 MiB 分块，以 multipart 传输。Vite 开发与 Nginx 部署使用同一协议。每块限长并校验，服务端保存已接收索引，缺块可续传，完成后流式计算整文件摘要。预留写盘空间，清理到期临时块。
- 复用 `UPLOAD_DIR` 配置，允许另设 `CLIP_MEDIA_ROOT`。专用私有目录按 `品牌ID/商品ID/成片ID/` 划分，含原片、帧索引、预览、修复成品和缓存。临时文件校验成功后原子移入。用户文件名只作来源信息。数据库备份要同时覆盖原片和不可重建的输出，并验证恢复。
- 按 Q63 在授权品牌和商品范围内共享原料。创建人用于追溯，不限制同一授权商品内其他剪辑成员取用。只在用户获准访问的商品内返回重复命中结果。相同片段来自不同成片时各自入库，不因相似度高而合并。
- 帧序号从 0 起，按实际展示顺序编号。帧索引记录原始 PTS、时基、可回退的关键帧位置及末帧结束时间。区间统一为左闭右开。变帧率成片依据实际 PTS 映射，不能用平均帧率直接换算。单帧无法匹配时提示索引异常，不猜测边界。
- 导出绑定本次选定的切点修订号。先应用已保存的边界，再按 Q76 剔除整段残片。镜头组取材时将组区间与全部保留区间求交，按时间顺序拼接，保留源片与输出的时间映射。源片不改写。缓存标识包含修订号与处理规则，避免校正后沿用旧导出。
- 浏览器代理视频用于连续播放。暂停或单步时按原片索引取帧，从前一可定位位置解码到目标，同时核实帧号。旧请求返回时不能覆盖新选中帧。精确切割解码到目标边界再编码，保留方向与实际时序，用相同时间边界处理音频并复查成品首尾。
- 原站 API 客户端使用 Bearer。预览可通过认证接口签发短时、单资源、只读的同源媒体会话，使用受限 Cookie 和 HTTP Range 读取，逐次检查会话与访问范围。禁止在地址或日志里放长期 JWT、真实磁盘路径。播放凭证失效时刷新并恢复原位置，帧图用带鉴权的二进制请求。

## 4　接口与规划

统一前缀 `/api/v1/clip-lab`。复用 [品牌商品树](https://github.com/prettyYin/kuaishou-comment-decoration/blob/b06e1bbe7fa159d35dd3bbd1587f6396613d248e/backend/app/api/v1/brands.py) 的 `GET /api/v1/brands/tree`。列表按原项目习惯返回 `items` 和 `total`。

| 接口 | 用途 |
|---|---|
| `POST /batches`、`GET /batches/{id}` | 一次确认批次清单，逐条回显当前状态、历史命中、取消及错误。 |
| `POST /uploads`、`GET /uploads/{id}` | 按批次项初始化上传、查询已接收块和到期时间。 |
| `PUT /uploads/{id}/parts/{n}`、`POST /uploads/{id}/complete` | 幂等接收分块，按序合并、校验。命中历史时返回已有 source_id 与状态，否则创建成片和检测任务。 |
| `GET /sources`、`GET /sources/{id}` | 商品内分页、来源信息、当前答案与运行状态。 |
| `GET /sources/{id}/remix` | 已实现。返回完整位置、口播、匹配或保留原因、候选实际区间和速度、方案摘要 token。默认只选去字幕成品。trial=true 仅供开发标注人员核对带原字幕素材。 |
| `POST /sources/{id}/remix` | 需读取与导出权限。请求体含 token、trial、starts（选中位置的原片起始帧）。服务端重算并核对方案，冻结实际取材和文件信息，写入 clip_jobs 的 remix 任务。无匹配或空选择不生成。 |
| `GET /sources/{id}/remixes`、`GET /remixes/{job_id}` | 最近任务编号和单个任务状态。结果包括冻结方案、输出帧数、正式导出状态。服务端私有媒体键不返回。 |
| `GET /remixes/{job_id}/preview`、`POST /remixes/{job_id}/exports` | 分别获取对照代理和原尺寸 MP4。服务端检查品牌、商品、修订、文稿与文件，输入失效返回 409。导出权限单独检查。 |
| `POST /sources/{id}/media-session`、`GET /sources/{id}/preview` | 申请媒体会话、分段播放。 |
| `GET /sources/{id}/frames/{n}` | 返回带实际帧号和时间戳的图像。校验越界请求。 |
| `POST /sources/{id}/jobs`、`GET /jobs/{id}` | 显式重跑、按阶段重试、查询进度和错误。重新分析不自动替换已确认结果。 |
| `GET /sources/{id}/timeline`、`POST /sources/{id}/drafts` | 读取指定运行或确认结果，从只读结果创建标注草稿。 |
| `PATCH /drafts/{id}`、`POST /drafts/{id}/confirm` | 带操作 ID 和期望修订号增量保存，冲突返回 409。整批操作共享批次操作 ID，支持整批撤销。确认指定范围 cuts、actions 或 groups，分别更新确认指针。 |
| `GET /actions`、`POST /actions` | 查询有效动作，开发者维护标准词。 |
| `GET /sources/{source_id}/portrait-replacements/{version}/{shot}` | 已实现[爆款美好妆造候选核对](library-handoff.md#替换核对与后续重复度滑块)。仅开放给启用开发模式且有读取和标注权限的账号。默认避开本片已用画面，`keep_others=false` 只比较目标单元。切点版本过期返回 409。 |
| `GET /assets` | 已实现。按 brand_id、spu_id、source_id、category、subtype、search 筛选。page 从 1 开始，page_size 默认 12。组合命中时折叠成员，按动作查找时可直接命中推荐段里的演示。 |
| `GET /assets/{id}` | 返回当前条目、有序直接子项、上级、口播区间边界、单镜动作及可用片段。传 search 可获得匹配的直接子项 ID。详情、预览、导出和候选请求可传返回的 segment 序号。禁止自行指定帧范围。 |
| `GET /assets/{id}/candidates` | 普通原料试配。同品牌同商品，默认避开片内已用画面。可传 keep_others、local、required 特征词、duration_ms 最短时长。时长默认按原速覆盖目标。返回候选、口播明确要求及无候选原因。 |
| `POST /assets/plan` | 只读试配。ids 为同一成片的 1～200 个互不重叠的普通原料 ID。按传入顺序返回替换建议或保留原因。status 为 ready、partial 或 unchanged。不会触发导出、增加引用或回写样本。 |
| `GET /assets/{id}/related` | 爆款美好妆造的已入库同源剪法及已确认不同源的同类候选。每组首项为首选。keep_others 默认开启，保留位置包含尚无去字幕成品的单元。推测依据及内部来源键仅供开发核对。 |
| `GET /assets/{id}/cover`、`GET /assets/{id}/preview`、`POST /assets/{id}/exports` | 每次核对品牌、在用商品和权限，返回私有 JPEG 或 MP4。导出另需 clip_lab:export，文件名复用入库时分配的编号。 |
| `GET /assets/imports`、`POST /assets/imports/retry` | 每页 50 条任务，支持品牌和商品筛选。持有 clip_lab:import 的读者可提交 `{"ids":[1,2]}` 重试失败或部分成功的本机任务，返回 queued 数量。 |

## 5　权限、任务与恢复

复用 [前端鉴权](https://github.com/prettyYin/kuaishou-comment-decoration/blob/b06e1bbe7fa159d35dd3bbd1587f6396613d248e/frontend/src/lib/auth.tsx)、[后端权限目录](https://github.com/prettyYin/kuaishou-comment-decoration/blob/b06e1bbe7fa159d35dd3bbd1587f6396613d248e/backend/app/core/rbac.py)、[角色种子](https://github.com/prettyYin/kuaishou-comment-decoration/blob/b06e1bbe7fa159d35dd3bbd1587f6396613d248e/backend/app/seed.py#L122-L184) 和品牌范围。新增 `clip_lab:read`、`clip_lab:import`、`clip_lab:annotate`、`clip_lab:train`、`clip_lab:export`。开发标注和训练还须检查服务端开发开关，正式用户不会看到审核队列。前端菜单仅控制可见性，服务端逐项验证操作权限、源片归属与商品状态。纯演示账号不接触真实数据。

- 排队 → 执行中 → 成功、失败或已取消。领取任务时用数据库条件更新和租约，只有领取成功的进程才能工作。短事务内写进度，解码期间不持有数据库写锁。
- 文件输出使用单次尝试的临时目录和完成标记。进程重启后收回过期租约，按已完成阶段续作。旧执行者不能发布结果。单条失败不阻塞整批。
- 同参数独立重算用于验证一致性，固定源文件、工具、解码方式、模型、参数和排序。复用缓存只验证历史记忆。训练及模型发布单独审计，可返回前一模型。
- 原站 [启动模块注册](https://github.com/prettyYin/kuaishou-comment-decoration/blob/b06e1bbe7fa159d35dd3bbd1587f6396613d248e/backend/app/main.py#L103-L108) 对导入错误有容错。集成测试需要检查新旧业务路由同时存在，防止某项视频依赖缺失时其他模块也消失。
