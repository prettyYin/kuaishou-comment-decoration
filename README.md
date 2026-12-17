# 红脉工坊 (HongMai Studio)

快手磁力金牛素材包装、直播间开播监控与创作者视频管理工具。

![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![TypeScript](https://img.shields.io/badge/TypeScript-5.7-3178C6?logo=typescript&logoColor=white)
![Database](https://img.shields.io/badge/DB-SQLite%20%7C%20MySQL%208.0%20%2F%208.4-4479A1)

## 功能概览

| 模块 | 说明 |
| --- | --- |
| 直播间监控 | 轮询快手直播间开/下播状态，支持防抖阈值、监控时段及多飞书通知组卡片推送 |
| 素材台账与包装 | 批量查短链入库、评论/点赞/收藏组合下单、落地进度轮询、投放指标快照与磁力金牛自动打标「已包装」 |
| 内容库与自动回评 | 按品牌与归属商品（SPU）管理文案分组（按创建人隔离），支持评论落地后自动回复 |
| 自动化规则 | 结合磁力金牛标准+全站推广投放指标（消耗、GMV、ROI、3s/5s/完播率等）筛选素材，支持归属商品回填、5~10s 串行防频下单队列与余额恢复自动续单 |
| 视频可见性管理 | 扫码或 Cookie 绑定快手创作者账号，支持同步主页后批量删除作品及操作留痕 |
| 权限与凭据管理 | JWT + 细粒度 RBAC + 多品牌隔离，Fernet 加密凭据池、登录态保活告警与全量审计 |

## 适配平台

- **业务平台**：快手磁力金牛（标准/全站推广）、快手主站与直播间（暂不支持其他广告平台）
- **外部生态**：嗨创（Yunyeka）下单接口、飞书群机器人、SandBase（可选短链兜底）
- **运行环境**：Windows / Linux (Docker) / macOS；数据库支持 SQLite 与 MySQL 8.0 / 8.4；现代桌面浏览器访问

## 前置条件

- **磁力金牛开放平台资质（必需）**：完成企业开发者认证并创建应用（`AppID` / `Secret`），开通视频库、标准/全站报表、打标及评论查评/回复权限，并获得目标广告主 OAuth 授权。
- **嗨创 API 凭据与 IP 白名单（包装必需）**：获取 `TokenID` / `TokenKey`，并将**后端服务器固定公网 IP** 加入白名单（终端用户无需单独加白）。
- **可选配置**：飞书群机器人 Webhook（开播/余额/登录态告警）、快手创作者登录态（批量删作品）、SandBase API Key（短链兜底，代理见 [docs/sandbase-overseas-relay.md](docs/sandbase-overseas-relay.md)）。
- **基础环境**：本地需 Python 3.12+（[`uv`](https://docs.astral.sh/uv/)）与 Node.js 22+；生产推荐 Docker Compose 或固定公网 IP 服务器 + MySQL 8.0 / 8.4。

## 界面预览

> 以下截图为演示数据，仅供参考。

### 1. 数据总览看板

集中展示在播直播间、台账素材总数、进行中包装单、嗨创账户余额以及直播间实时状态与最近包装订单。

![数据总览看板](docs/images/01-dashboard.png)

### 2. 素材短链与包装台账

支持批量查短链入库、从磁力金牛视频库挑选导入、多维度筛选（品牌/商品/包装状态/金牛打标状态）及投放指标快照查看。

![素材短链与包装台账](docs/images/02-materials-ledger.png)

### 3. 包装与订单中心

按素材聚合展示包装订单，清晰呈现「自动化」来源标签与对应规则、评论/点赞落地进度、自动回评进度及评论快照，支持按「下单来源（自动化 / 手动）」等更多条件筛选。

![包装与订单中心](docs/images/03-order-center.png)

### 4. 自动化包装引擎与试运行预览

- **规则列表**：支持绑定归属商品与磁力金牛账户、配置关键词与投放指标条件（消耗、GMV、ROI、订单数、完播率等）、查看排队下单与「今日已下」统计，并内置「局部遮罩加载」「日志逐笔订单明细」与「余额不足暂停/恢复自动续单」。

![自动化包装规则](docs/images/04-automation-rules.png)

- **试运行预览**：真实执行前可零扣费试运行扫描，直观核对命中素材、预估费用、当前余额及标准推广 + 全站推广聚合指标（含 3s 完播率、5s 完播率、完播率）。

![自动化试运行预览](docs/images/05-automation-dryrun.png)

### 5. 直播间开播监控

实时监控多品牌达人直播间状态，支持公开探测/中转探测、防抖阈值控制、批量启停及飞书群通知推送。

![直播间开播监控](docs/images/06-live-monitor.png)

## 技术栈

| 层级 | 选型 |
| --- | --- |
| 后端 | Python 3.12 (`uv`) · FastAPI · SQLAlchemy 2.0 · Alembic · APScheduler · httpx · Playwright |
| 前端 | React 19 · TypeScript · Vite · Tailwind CSS v4 · React Router · Framer Motion |
| 数据库 | SQLite (WAL，本地开发) / MySQL 8.0 / 8.4 (生产环境，通过 `DATABASE_URL` 切换) |
| 部署 | Docker Compose (Nginx + FastAPI + MySQL) / Windows 计划任务脚本 |

## 目录结构

```text
.
├── backend/              # FastAPI 应用、Alembic 迁移与 pytest 测试
├── frontend/             # React + Vite 前端工程
├── deploy/               # Dockerfile、Nginx 配置及 Windows 部署脚本
├── docs/                 # MySQL 迁移指南、网络中转配置等文档及系统界面截图 (docs/images/)
├── docker-compose.yml    # 生产编排 (MySQL + Backend + Frontend)
├── start_local.ps1       # Windows 本地一键启动脚本
└── .env.example          # 环境变量模板
```

## 快速开始

### 本地开发

前提：已安装 [`uv`](https://docs.astral.sh/uv/) 与 Node.js 22+。

**Windows 一键启动**（自动生成本地密钥、执行数据库迁移并拉起前后端）：

```powershell
.\start_local.ps1
```

**手动启动**：

```powershell
Copy-Item .env.example .env

# 后端
cd backend
uv sync --python 3.12
uv run --python 3.12 alembic upgrade head
uv run --python 3.12 uvicorn app.main:app --host 127.0.0.1 --port 8000

# 前端（新开终端）
cd ..\frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

启动后访问 `http://127.0.0.1:5173`，接口文档位于 `http://127.0.0.1:8000/docs`。

### Docker Compose 部署

```bash
cp .env.example .env
# 编辑 .env，修改 FERNET_KEY、JWT_SECRET_KEY、INITIAL_ADMIN_PASSWORD 与数据库密码

docker compose up -d --build
```

默认入口为 `http://<host>:${APP_PORT:-80}`，健康检查接口为 `/api/v1/health`。

## 配置说明

- **核心密钥**：在 `.env` 配置 `FERNET_KEY`、`JWT_SECRET_KEY` 与 `INITIAL_ADMIN_PASSWORD`（`start_local.ps1` 自动生成）；`FERNET_KEY` 用于加密库内所有 Token/Cookie/密钥，迁移环境时务必保持一致。
- **数据库切换与迁移**：本地默认 SQLite，生产改 `DATABASE_URL` 即可切换 MySQL 8.0 / 8.4；SQLite 无损迁移指南见 [docs/mysql-migration.md](docs/mysql-migration.md)。
- **多环境调度隔离**：通过 `SCHEDULER_ENABLED` 控制定时任务开关，测试环境复用线上 Token 时建议设置 `SCHEDULER_DISABLED_JOBS=kuaishou_token_refresh_job,account_session_keepalive_job`，防止本地续期顶掉线上 Token。
- **外部凭据**：磁力金牛 OAuth、创作者账号、SandBase 与嗨创凭据均在「系统与配置」录入，后端 Fernet 加密存储。
- **网络代理**：SandBase 如需代理，可在系统内配置 HTTP/SOCKS5 或中转节点，详见 [docs/sandbase-overseas-relay.md](docs/sandbase-overseas-relay.md)。

## 测试与构建

自动化测试已对外部付费与写操作接口做 Mock，不会消耗真实余额：

```powershell
# 后端测试
cd backend
uv run --python 3.12 pytest -v

# 前端类型检查与构建
cd ..\frontend
npm run typecheck
npm run build
```

## 注意事项

- 严禁提交 `.env`、数据库文件及真实 Token/Cookie 到仓库。
- 自动化规则涉及真实扣费，启用前请先使用「试运行预览」核验并配置余额告警。
- 仅限在合法授权的投放账号与业务范围内使用，请遵守相关平台服务协议。
