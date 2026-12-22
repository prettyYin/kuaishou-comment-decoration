# V0.1 开发契约

本地联调约定。V0.1 验证物理镜头边界与原声试导出，不将试导出算作裂变、命名入库、动作模型识别或去字幕。先完成此闭环，再按总览的顺序迭代。

## HTTP

前缀 `/api/v1/clip-lab`。沿用 Bearer 登录、品牌和商品授权。读取须 `clip_lab:read`，导入和失败重试另需 `clip_lab:import`，校正和确认另需 `clip_lab:annotate` 与 `settings.CLIP_LAB_DEV`。导出及下载另需 `clip_lab:export`。所有路径 ID 为整数，批次 ID 由客户端生成 UUID 字符串。媒体根目录取 `Path(settings.CLIP_MEDIA_ROOT)`。

- POST /uploads JSON `{spu_id:number, brand_id:number, batch_id:string, filename:string, size_bytes:number}` 返回 `{upload_id:number, chunk_size:number, received:number[]}`。每个文件独立，4 MiB，分块从 0 编号。
- PUT /uploads/{id}/parts/{n} multipart 的字段 file，返回 `{ok:true}`。GET /uploads/{id} 返回与初始化一致的进度。
- POST /uploads/{id}/complete 返回 `{source_id:number, duplicate:boolean}`，新片自动排队。失败显示 detail。
- GET /sources 支持 page、page_size、brand_id、spu_id、search、status、batch_id、created_by、date_from、date_to，返回 `{items:ClipSource[],total:number}`。日期为 YYYY-MM-DD。GET /sources/{id} 返回 ClipDetail。POST /sources/{id}/retry 失败时重试。
- GET /filters 仅在有权查看的成片范围内返回首次导入人 creators 与最近 100 个批次 batches。重复项可以在新的批次里找到，成片本身仍显示首次导入人及时间。
- GET /sources/{id}/cover、/preview、/frames/{n} 分别为 JPEG、MP4、JPEG。V0.1 由带 Bearer 的客户端二进制请求获取 Blob URL。使用代理视频，释放旧 URL。不给 URL 加 JWT。
- PATCH /sources/{id}/cuts JSON `{cuts:number[],version:number,confirm:boolean}`，返回 ClipDetail。乐观锁过期 409。草稿与确认均保存，重开默认最后草稿，保留 confirmed_cuts 和 original_cuts。confirmed_cuts 为 null 表示尚未确认，空数组表示确认无切点。
- POST /sources/{id}/exports JSON `{version:number}`，返回 ClipExport，按指定当前版本（可含已保存草稿）生成试导出。GET /exports/{id} 返回 ClipExport，GET /exports/{id}/download 下载 zip（剪辑后的独立 mp4 和映射清单）。

## 前端

由主会话实现 `@/lib/clipLab`。类型为 named exports。接口方法为 `clipApi` 的属性，全部返回 Promise。帧号含起不含止。frames 时间数组为零基毫秒，尾端用 duration_ms。分析结果 work_dir/index.json 中由引擎写 frame_times_ms。截图与导出路径按真实源帧解码。

```ts
export interface ClipSource {
  id: number
  brand_id: number
  spu_id: number
  brand_name: string
  spu_name: string
  original_name: string
  size_bytes: number
  created_at: string
  created_by: number
  creator_name: string
  status: 'queued' | 'processing' | 'ready' | 'failed'
  progress: number // 0–100
  error: string | null
  duration_ms: number
  frame_count: number
  width: number
  height: number
  fps: number
  has_audio: boolean
  segment_count: number
  confirmed: boolean
}
export interface ClipDetail extends ClipSource {
  engine: string
  frame_times_ms: number[]
  cuts: number[]
  original_cuts: number[]
  confirmed_cuts: number[] | null
  version: number
}
export interface ClipExport {
  id:number
  status:'queued'|'processing'|'ready'|'failed'
  progress:number
  error:string|null
}
// clipApi methods
detail(id:number):Promise<ClipDetail>
preview(id:number,signal?:AbortSignal):Promise<Blob>
frame(id:number,n:number,signal?:AbortSignal):Promise<Blob>
cover(id:number,signal?:AbortSignal):Promise<Blob>
saveCuts(id:number,cuts:number[],version:number,confirm:boolean):Promise<ClipDetail>
startExport(id:number,version:number):Promise<ClipExport>
exportStatus(id:number):Promise<ClipExport>
downloadExport(id:number):Promise<Blob>
```

## 引擎

模块 app.services.clip_engine。analyze(source:Path,work_dir:Path) 返回 width、height、fps、duration_ms、frame_count、has_audio、cuts、engine 的字典，写 preview.mp4、cover.jpg 和 index.json。frame_jpeg(source,work_dir,index) 返回 bytes。export_clips(source,work_dir,cuts,output_dir) 按时间顺序返回剔除 1～3 帧独立段后的文件列表，声音同步裁剪。CLIP_FFMPEG、CLIP_FFPROBE 或 PATH 指定程序。
