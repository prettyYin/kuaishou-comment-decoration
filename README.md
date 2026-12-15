# 快手直播间监控、素材短链包装台账与视频可见性管理系统

面向生产内部运营团队的快手全链路运营工作台（跑红集团内部应用），集成了 **多快手直播间监控 & 飞书通知组**、**素材查短链 + 一站式包装 + 内容库 + 台账明细 + 磁力金牛自动打标「已包装」**、以及 **创作者平台视频一键隐藏/恢复公开** 三大核心业务模块，并配备 **多品牌 RBAC 权限隔离**、**纯数据库驱动的品牌-SPU 动态二级分类**、**5 套护眼主题切换**、**Fernet 加密凭据底座** 与 **全量脱敏操作审计**。

---

## 1. 系统架构与技术栈

- **后端（`backend/`）**：Python 3.12（`uv` 管理）+ FastAPI + SQLAlchemy 2.0（同步 `Session`）+ Alembic + APScheduler（`BackgroundScheduler`）+ httpx + Playwright
- **数据库**：双引擎兼容 —— 本地开发默认 **SQLite（WAL 模式）**，生产通过环境变量 `DATABASE_URL` 或 Docker Compose 一键切换 **MySQL 8.0（utf8mb4）**
- **前端（`frontend/`）**：React 19 + TypeScript + Vite + Tailwind CSS + Framer Motion + Lucide Icons
- **安全与审计**：
  - JWT 登录认证（无自助注册，账号由超级管理员分配）
  - 标准 RBAC + 多品牌数据隔离（`users` / `roles` / `permissions` / `brands` / `user_brands` / `brand_spus`），前后端双重鉴权与跨品牌越权拦截
  - 所有外部 API 密钥与 Cookie 均使用 **Fernet** 对称加密落库
  - 全量操作审计日志（`audit_logs`）自动递归脱敏密码、密钥、Token 与 Cookie
- **历史展示页归档**：原根目录静态展示页已归档至 `docs/legacy_showcase.html`

### 仓库结构

```text
.
├── .env.example                 # 环境变量模板（严禁提交真实密钥的 .env）
├── .gitignore
├── docker-compose.yml           # MySQL 8.0 + Backend + Frontend(Nginx) 生产编排
├── start_local.ps1              # Windows 本地一键启动脚本 (PowerShell)
├── start_local.bat              # Windows 本地一键启动入口 (双击运行)
├── deploy/
│   ├── backend.Dockerfile       # Python 3.12 + uv + Playwright Chromium 镜像
│   ├── frontend.Dockerfile      # Node 22 构建 + Nginx Alpine 运行镜像
│   └── nginx.conf               # SPA 路由与 /api/ 反向代理（支持 10M 图片上传）
├── docs/
│   └── legacy_showcase.html     # 原静态展示页归档
├── backend/                     # FastAPI 后端、Alembic 迁移与 pytest 测试
└── frontend/                    # React 19 + Vite 前端工程
```

---

## 2. 本地开发快速启动（Windows / `uv` + SQLite + Vite）

> 本机需预先安装 [`uv`](https://docs.astral.sh/uv/)（用于管理 Python 3.12 环境）与 **Node.js 22+ / npm**。

### 方式一：一键启动（推荐）

直接双击运行根目录 **`start_local.bat`**，或在 PowerShell 中执行：

```powershell
.\start_local.ps1
```

脚本将自动完成以下操作：
1. 若根目录不存在 `.env`，自动从 `.env.example` 复制创建；
2. 进入 `backend/` 执行 `uv sync --python 3.12`；
3. 自动检测 `.env` 中的 `FERNET_KEY` 与 `JWT_SECRET_KEY`，若仍为占位符则自动生成并持久化写入 `.env`；
4. 执行 `uv run --python 3.12 alembic upgrade head` 初始化/升级 SQLite WAL 数据库；
5. 检查 `frontend/node_modules`（缺失时自动运行 `npm install`）；
6. 分别启动后端（`http://127.0.0.1:8000`）与前端（`http://127.0.0.1:5173`）。

### 方式二：手动分步启动

```powershell
# 1. 准备环境变量文件（请勿提交 .env 到 Git）
Copy-Item .env.example .env

# 2. 后端依赖同步、密钥生成与数据库迁移
cd backend
uv sync --python 3.12
uv run --python 3.12 python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# 将生成的密钥填入根目录 .env 的 FERNET_KEY，并设置强随机 JWT_SECRET_KEY
uv run --python 3.12 alembic upgrade head
uv run --python 3.12 uvicorn app.main:app --host 127.0.0.1 --port 8000

# 3. 新终端启动前端
cd ..\frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

启动后访问：**`http://127.0.0.1:5173`**（后端 Swagger 文档：`http://127.0.0.1:8000/docs`）。

---

## 3. 生产部署（Docker Compose + MySQL 8.0）

生产环境通过 `docker-compose.yml` 一键拉起 `mysql`（MySQL 8.0）、`backend`（FastAPI + Alembic + Playwright）与 `frontend`（Nginx 静态托管 + `/api/` 反向代理，`client_max_body_size 10M`）：

```bash
# 1. 准备生产环境变量文件
cp .env.example .env

# 2. 务必修改 .env 中的安全配置：
#    - FERNET_KEY（Fernet Base64 密钥）
#    - JWT_SECRET_KEY（高强度随机字符串）
#    - INITIAL_ADMIN_PASSWORD（管理员初始密码）
#    - MYSQL_ROOT_PASSWORD / MYSQL_PASSWORD
#    - CORS_ORIGINS（生产访问域名，例如 https://ops.example.com）

# 3. 构建并启动三服务栈
docker compose up -d --build

# 4. 查看服务状态与日志
docker compose ps
docker compose logs -f backend
```

默认对外入口为 `http://<服务器IP>:${APP_PORT:-80}`，后端健康检查路径为 `/api/v1/health`。上传的精包配图与 MySQL 数据分别持久化在 Docker 命名卷 `backend_uploads` 与 `mysql_data` 中。

---

## 4. 初始账号与 RBAC 权限体系

- **无自助注册**：所有用户由超级管理员在「用户与角色管理」后台创建并分配角色。
- **首次启动初始化**：系统启动时读取 `.env` 中的 `INITIAL_ADMIN_USERNAME`（默认 `admin`）与 `INITIAL_ADMIN_PASSWORD`（默认 `Admin@123456`），幂等创建默认超级管理员账号（首次登录后请立即修改密码）。
- **预设三角色**：
  - `super_admin`（超级管理员）：拥有全部业务权限（含 `brand:manage`、`rbac:manage`、`system:config`、`audit:read`）及全品牌跨品牌全局视角。
  - `operator`（运营人员）：拥有直播间监控、飞书通知组、素材短链、评论库、下单/退款、金牛打标「已包装」、视频可见性操作权限（受所属品牌数据隔离约束，无 RBAC、系统配置与审计日志权限）。
  - `viewer`（只读访客）：仅具备所属品牌内的 `live:read` 与 `material:read` 查看权限，所有写操作按钮与接口均被前后双重拦截。

---

## 5. 外部接口与系统设置（含 Phase 0 磁力金牛 OAuth）

使用 `super_admin` 登录系统后，进入 **「系统设置」** 页面配置并加密存储以下外部凭据（严禁硬编码到代码或仓库中）：

1. **快手磁力金牛开放平台（`kuaishou_open`）**：
   - 填写 `app_id` 与 `app_secret`；
   - 通过浏览器完成 OAuth 授权获取最新一次性的 `auth_code` 后，在系统设置的 **「OAuth 授权码换取 Token」** 表单提交 `auth_code`，系统将调用 `POST https://ad.e.kuaishou.com/rest/openapi/oauth2/authorize/access_token` 换取 `access_token`、`refresh_token` 与 `advertiser_id` 并以 Fernet 加密入库，后续到期前自动刷新。
2. **磁力金牛 Web 登录态（`kuaishou_dsp_web`，可选）**：用于两级「已包装」打标降级策略的 Tier 2 兜底。
3. **快手 Web 探测小号 Cookie（`kuaishou_live_web`，可选）**：用于外部公开直播间 Web 错峰探测。
4. **SandBase（`sandbase`）**：配置 Bearer API Key，用于生成素材分享短链及可选的直播间状态兜底查询。
5. **嗨创（`yunyeka`）**：配置多轮 `TokenID` 与 `TokenKey`（余额不足自动切换），并在 **「系统与接口配置 → 嗨创粗包商品配置」** 中同步商品与下单填写规则。

---

## 6. 核心业务流程概览

### 模块一：多快手直播间监控 & 飞书通知组
- 支持 **快手号 / 快手主页链接 / 快手直播间链接** 三选一输入，自动解析生成规范直播间地址与主播昵称。
- 双数据源探测：磁力金牛已授权达人走官方免费接口（`living_status == 3`）；外部公开直播间采用 3~7s 错峰延迟 Web 探测（可选小号 Cookie），并支持单房间开启 SandBase 兜底/切换；风控或网络异常仅标记 `check_error`，绝不误报下播。
- 支持配置防抖次数（默认连续 2 次状态变更触发）与监控时段（如 `09:00–23:00`），同一次下播仅推送 1 条飞书通知卡片（使用字段「下播时间」，不 `@` 群成员）。
- 支持按「飞书通知组」管理多个 Webhook 及可选加签密钥（Secret），支持单条 Webhook 测试推送；看板支持单击直播间卡片直达直播间（内部操作按钮防冒泡）。

### 模块二：素材短链 + 包装内容库 + 台账明细 + 金牛自动打标「已包装」
- 支持单条/批量粘贴素材ID，按所属品牌与商品(SPU)归类，自动拉取磁力金牛 `photo_name` 与 SandBase 短链（本地缓存省费用，支持手动刷新）。
- 包装内容库分为 **粗包（纯文本，支持多行批量导入）** 与 **精包（图评，支持配图上传）**，支持按品牌与 SPU 分组管理；下单时优先匹配同品牌同 SPU 分组，随机抽取 N 条（默认 10 条），优先避开该短链历史已用评论并支持预览换一批，支持对同一素材多次叠加下单。
- 粗包对接嗨创下单与后台每 30s 批量查单（`type=1`），实时展示 `orderStartNum/orderEndNum` 进度，`orderCode == 92` 完成时自动触发打标「已包装」；支持申请退款。精包下单后进入待人工确认状态，点击 **「确认精包完成」** 后触发打标「已包装」。
- 「已包装」打标具备幂等防重复（若 `photo_tag` 已含 `已包装` 则直接跳过）与两级降级策略：`Tier 1` 官方 DSP 接口更新 `photo_tag: ["已包装"]`（绝不修改原 `photo_name`）→ `Tier 2` 金牛 Web Cookie 打标，支持失败一键重试。

### 模块三：视频一键隐藏与恢复公开
- 支持绑定单个或多个快手创作者服务平台（`cp.kuaishou.com`）账号（Cookie 粘贴或本地 Playwright 扫码捕获，带活性检测）。
- 支持单条/批量一键将视频设为 **「仅自己可见（隐藏）」**，并在需要时一键 **「恢复公开」**，状态按 `photo_id` 同步回模块二素材台账并记入审计日志。

---

## 7. 测试与构建验证命令

所有自动化测试均对付费与写操作外部接口（嗨创下单/退款、SandBase 付费接口、快手打标/隐藏/恢复）进行 Mock，不消耗真实余额或变更线上数据。

```powershell
# 后端单元测试与集成测试
cd backend
uv run --python 3.12 pytest -v

# 前端 TypeScript 类型检查与生产构建
cd ..\frontend
npm run typecheck
npm run build
```
