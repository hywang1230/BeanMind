# Docker 部署指南（BeanMind 5.0）

本文档对应仓库内当前 Docker 文件：`Dockerfile`、`docker-compose.yml`、`docker-entrypoint.sh`。

BeanMind 为**单机、单账本、单写者**部署：无登录、无权限、无远端同步、无 AI/LLM 外部调用；备份由 NAS 或部署环境负责。

## 前置要求

- Docker 20.10+
- Docker Compose v2+

## 镜像内容

多阶段构建的一体化镜像：

1. **前端**：`node:22-alpine` 构建 Vue 3 + Tailwind CSS v4 + Vite PWA，产物复制到 `frontend/dist`
2. **后端**：`python:3.12-slim`，用 `uv` 按 `pyproject.toml` / `uv.lock` 安装依赖
3. **运行**：同一进程内用 FastAPI 提供 `/api/v1/*` API，并托管前端静态资源

| 项 | 值 |
|----|-----|
| 镜像名 | `pionnerwang/beanmind` |
| 默认标签 | `latest` |
| 容器工作目录 | `/home/app/project` |
| 对外端口 | `8000` |
| 启动命令 | `uvicorn backend.main:app --host 0.0.0.0 --port 8000` |
| 健康检查 | `GET /health` → `{"status":"ok"}` |

## 快速开始

### 方式一：Docker Compose（推荐）

1. **准备环境变量**

   ```bash
   cp .env.example .env
   ```

2. **启动**

   ```bash
   # 使用已发布镜像
   docker compose up -d

   # 或本地构建后启动
   docker compose up -d --build
   ```

3. **访问**

   - 应用：http://localhost:8000（空目录挂载时自动进入 3 步建账向导）
   - API 文档：http://localhost:8000/docs
   - 健康检查：http://localhost:8000/health

### 方式二：Docker Run

```bash
docker run -d \
  --name beanmind \
  -p 8000:8000 \
  -v "$(pwd)/data:/home/app/project/data" \
  -v "$(pwd)/logs:/home/app/project/logs" \
  -e DATA_DIR=/home/app/project/data \
  -e LEDGER_FILE=/home/app/project/data/ledger/main.beancount \
  -e DATABASE_FILE=/home/app/project/data/beanmind.db \
  -e LOG_DIR=/home/app/project/logs \
  -e CORS_ORIGINS='*' \
  -e DEBUG=false \
  pionnerwang/beanmind:latest
```

## 环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `DATA_DIR` | `/home/app/project/data` | 数据根目录 |
| `LEDGER_FILE` | `/home/app/project/data/ledger/main.beancount` | Beancount 主入口文件 |
| `DATABASE_FILE` | `/home/app/project/data/beanmind.db` | SQLite v5 数据库文件 |
| `LOG_DIR` | `/home/app/project/logs` | 日志目录 |
| `SCHEDULER_ENABLED` | `true` | 是否启用周期记账与月度外汇局汇率后台调度 |
| `SCHEDULER_HOUR` | `12` | 定时调度小时 |
| `SCHEDULER_MINUTE` | `0` | 定时调度分钟 |
| `SCHEDULER_TIMEZONE` | `Asia/Shanghai` | 调度时区 |
| `CORS_ORIGINS` | `*` | 允许的 CORS 来源 |
| `LOG_LEVEL` | `INFO` | 日志级别 |
| `DEBUG` | `false` | 调试开关 |

## 数据持久化与投影维护

| 容器路径 | 说明 |
|----------|------|
| `/home/app/project/data/ledger/` | Beancount 显式分片账本（唯一真值） |
| `/home/app/project/data/beanmind.db` | SQLite v5（应用配置 + 可重建查询投影） |
| `/home/app/project/logs/` | 应用日志 |

需要从 Beancount 全量重建投影时：

```bash
curl -X POST http://localhost:8000/api/v1/system/projection/rebuild
```

## 从 4.x 升级到 5.0

升级前先停止旧容器并备份宿主机 `./data/`：

```bash
docker compose down
cp -a ./data/beanmind.db /外部备份目录/beanmind-v4.db
cp -a ./data/ledger /外部备份目录/ledger-v4
```

使用镜像内自带的 `scripts/migrate_v5.py` 执行离线迁移（建议先不加 `--apply` 做 dry-run）：

```bash
docker compose run --rm --entrypoint python beanmind \
  scripts/migrate_v5.py \
  --ledger /home/app/project/data/ledger/main.beancount \
  --database /home/app/project/data/beanmind.db \
  --output-dir /home/app/project/data/v5-migrated \
  --apply
```

验证输出为 `projection: "READY", drift: 0` 后，可手动用 `/home/app/project/data/v5-migrated/{ledger,beanmind.db}` 替换原 `./data/{ledger,beanmind.db}` 并执行 `docker compose up -d`。

如需在迁移成功后自动删除旧数据，可追加 `--backup-dir /home/app/project/data/v4-safety-backup --remove-old`：脚本会在新目录发布并复检通过后，逐文件校验备份再删除旧数据库（含 sidecar 文件）与旧账本源文件；旧账本目录中的其他未引用文件会保留，任何失败都会保留旧数据且不会删除备份。
