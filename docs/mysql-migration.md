# SQLite → MySQL 8.x 无损切换指南

本文档适用于将本机测试环境或线上 Windows / Linux 生产环境的 `SQLite (backend/data/app.db)` **100% 无损迁移**至 `MySQL 8.0 / 8.4 LTS`，全程保留全部主键值、软删除记录、JSON 结构以及 Fernet 加密凭据（快手 OAuth Token、嗨创/SandBase 凭据、飞书 Webhook 无需重新授权），并支持秒级回滚。

---

## 一、迁移前准备

1. **安装 MySQL 8.0 / 8.4 LTS**（字符集统一使用 `utf8mb4`、`utf8mb4_unicode_ci`）。
2. **创建空数据库与专属账号**（以库名 `kuaishou_ops`、用户 `kuaishou` 为例）：

```sql
CREATE DATABASE IF NOT EXISTS `kuaishou_ops`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE USER IF NOT EXISTS 'kuaishou'@'127.0.0.1' IDENTIFIED BY '<强密码>';
CREATE USER IF NOT EXISTS 'kuaishou'@'localhost' IDENTIFIED BY '<强密码>';

GRANT ALL PRIVILEGES ON `kuaishou_ops`.* TO 'kuaishou'@'127.0.0.1';
GRANT ALL PRIVILEGES ON `kuaishou_ops`.* TO 'kuaishou'@'localhost';
FLUSH PRIVILEGES;
```

3. **切勿修改 `.env` 中的 `FERNET_KEY`**：`FERNET_KEY` 必须保持与原环境完全一致，否则已加密的 Token 与凭据无法解密。

---

## 二、线上环境无损切换步骤（以 Windows 服务器 `E:\Server` 为例）

### 1. 停止现有服务（防止迁移期间写入新数据）

```powershell
cd E:\Server
.\deploy\windows\stop-all.ps1
```

### 2. 完整备份原 SQLite 数据库

```powershell
$ts = Get-Date -Format "yyyyMMdd_HHmmss"
Copy-Item "E:\Server\backend\data\app.db" "E:\Server\backend\data\app.db.bak.$ts"
```

### 3. 拉取最新代码并执行一键无损迁移与强校验

```powershell
cd E:\Server
git pull origin main

cd E:\Server\backend
uv sync --python 3.12

uv run --python 3.12 python scripts/migrate_sqlite_to_mysql.py `
  --sqlite-path data/app.db `
  --mysql-url "mysql+pymysql://kuaishou:<强密码>@127.0.0.1:3306/kuaishou_ops?charset=utf8mb4" `
  --truncate-target
```

脚本会自动完成以下全部动作：
1. 对目标 MySQL 执行 `alembic upgrade head` 建好全部 33 张表结构；
2. 逐表保留原始主键 `id` 搬迁全量数据（兼容 JSON、布尔、高精度 Decimal、UTC 时间与软删除记录）；
3. 重置所有表的 `AUTO_INCREMENT` 为 `MAX(id) + 1`；
4. **逐表比对源/目标行数与最大主键 `id`**，并使用当前 `.env` 的 `FERNET_KEY` 实测解密全部加密凭据，出现任何差异立即报错退出。

确认终端输出 `[done] Lossless migration & verification PASSED across ... tables.` 后继续下一步。

### 4. 修改 `.env` 的 `DATABASE_URL` 并重启服务

编辑 `E:\Server\.env`，保留原有 `FERNET_KEY`、`JWT_SECRET_KEY` 等配置不变，仅注释原 SQLite 连接并写入 MySQL 连接：

```env
# DATABASE_URL=sqlite:///./data/app.db
DATABASE_URL=mysql+pymysql://kuaishou:<强密码>@127.0.0.1:3306/kuaishou_ops?charset=utf8mb4
```

重启服务并验证健康检查：

```powershell
cd E:\Server
.\deploy\windows\restart-all.ps1

Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
```

确认返回 `status: ok` 且 `database.connected: true` 即可。

---

## 三、秒级回滚方案

原 `backend/data/app.db` 在迁移过程中始终只读且已完整备份。如切换后发现任何异常需要回退：
1. 将 `.env` 中的 `DATABASE_URL` 改回 `sqlite:///./data/app.db`；
2. 执行 `.\deploy\windows\restart-all.ps1` 重启服务即可在 10 秒内恢复原 SQLite 运行状态。
