# BeanMind 5.0

BeanMind 是基于 Beancount 的单机个人财务系统，固定为单部署、单账本、单写者。

- **Beancount 唯一财务真源**：采用显式 `include` 分片账本结构（`meta/`、`prices/`、`assertions/`、`transactions/YYYY/MM.bean`），所有写操作经单一写协调器原子提交并分级校验。
- **SQLite v5 确定性投影**：保存应用配置与可随时重建的查询投影；全链路禁止浮点金额运算（`Decimal` / `BigInt`），无任何 AI/LLM 依赖。
- **双端自适应前端**：Vue 3 + TypeScript + Tailwind CSS v4 + Reka UI + Vite PWA，桌面端为高密度财务工作台，移动端为精简极速记账体验。
- **产品边界**：不提供登录、权限、远端同步或应用内备份；备份由 NAS 或部署环境负责。

## 启动

需要 Python 3.10+（推荐 3.12）、uv，以及 Node.js 20.19+ 或 22.12+。

```bash
cp .env.example .env
./start.sh
```

启动后访问：

- 前端（开发模式，已代理 `/api` 与 `/health`）：<http://localhost:5173>
- 后端与一体化静态托管（构建 `frontend/dist` 后）：<http://localhost:8000>
- API 文档：<http://localhost:8000/docs>

停止服务：

```bash
./stop.sh
```

也可以分别启动：

```bash
uv sync --frozen --dev
uv run uvicorn backend.main:app --reload
cd frontend && npm ci && npm run dev
```

首次启动且 `data/ledger/main.beancount` 不存在时，打开浏览器会自动进入 **3 步建账向导**（选择主币种 → 选择账户与分类 → 录入期初余额）。

## PWA 安装与更新

BeanMind 支持在手机或桌面浏览器中添加到主屏幕，并以独立窗口启动。PWA 仅缓存前端静态壳层；发现新版本时，页面会提示用户选择“立即更新”或“稍后”，不会在使用过程中静默切换版本。

- 本机可使用 `localhost` 验证 Service Worker。
- 手机或其他局域网设备访问时，部署环境必须提供 HTTPS，浏览器才会保证 Service Worker 和安装入口可用。
- PWA 不缓存 `/api` 与 `/health` 响应，不支持离线查账、离线记账、后台同步或失败写请求自动重放。

## 数据与恢复

默认账本入口是 `data/ledger/main.beancount`，数据库是 `data/beanmind.db`。流水、预算执行、报表与三大财务表均依赖 SQLite v5 投影；投影异常会进入 `DIRTY` 状态并拒绝返回可能错误的财务结果，但「账本健康与诊断」页仍保持可用。

投影可通过页面按钮或接口从 Beancount 全量重建：

```bash
curl -X POST http://localhost:8000/api/v1/system/projection/rebuild
```

SQLite 投影不得反向覆盖 Beancount。

### 从 4.x 离线升级到 5.0

升级前必须先停止旧版服务，备份完整 `data/ledger/` 与停机后的 `data/beanmind.db`：

```bash
cp -a data/beanmind.db /外部备份目录/beanmind-v4.db
cp -a data/ledger /外部备份目录/ledger-v4
```

1. **只读预览（dry-run）**：

```bash
uv run python scripts/migrate_v5.py \
  --ledger /外部备份目录/ledger-v4/main.beancount \
  --database /外部备份目录/beanmind-v4.db
```

若旧库包含早期 v3/v4 遗留的不可映射周期执行 ID，可显式追加 `--allow-unmatched-executions`（旧 ID 会归档到 `app_preferences` 保留审计与防重）。

2. **核对通过后写入新目录（apply）**：

```bash
uv run python scripts/migrate_v5.py \
  --ledger /外部备份目录/ledger-v4/main.beancount \
  --database /外部备份目录/beanmind-v4.db \
  --output-dir /临时输出目录/v5 \
  --apply
```

脚本会逐笔校验 128 位 `Decimal` 财务等价性、重建投影并核验 `state=READY` 与 `drift=0`，全部通过后才会原子发布到 `--output-dir`。

3. **校验通过后清理旧数据（可选）**：

```bash
uv run python scripts/migrate_v5.py \
  --ledger /外部备份目录/ledger-v4/main.beancount \
  --database /外部备份目录/beanmind-v4.db \
  --output-dir /临时输出目录/v5 \
  --backup-dir /外部备份目录/v4-safety-backup \
  --apply --remove-old
```

只有新目录发布并再次校验通过（v5 账本可加载、`schema_version=5`、`state=READY`、`migration-id-map.json` 一致）后，才会删除旧数据库（含 `-wal`/`-shm`/`-journal`）与旧账本源文件；旧账本目录中未被引用的其他文件会保留。指定 `--backup-dir` 时，删除前会复制旧数据并逐文件校验 SHA-256，备份目录必须不存在且位于旧账本目录和输出目录之外。

`--remove-old` 必须与 `--apply` 同时使用，dry-run 永远不会删除旧数据。迁移、校验或备份失败时会保留旧数据；发布前失败不会产生新目录，修正后可直接重试，清理阶段失败会回滚已暂存的旧文件。

## 验证

```bash
uv sync --frozen --dev
bash run_tests.sh               # 后端 pytest（临时数据，关闭调度器）

(cd frontend && npm ci)
(cd frontend && npm run test:run)
(cd frontend && npm run build)  # 含类型检查与 PWA 产物校验
```

## Docker 部署

详见 [DOCKER.md](DOCKER.md)。

## License

MIT
