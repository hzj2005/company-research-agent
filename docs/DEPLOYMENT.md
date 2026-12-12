# 部署指南

本项目提供两种部署方式：**Docker 一键部署**（推荐）和**本地源码运行**。
所有密钥只从环境变量读取，`.env` 已被 `.gitignore` 和 `.dockerignore` 排除，不会进仓库或镜像。

> **国内云服务器（阿里云 ECS 等）**：GitHub、DockerHub、ghcr.io 都可能拉不动，还有安全组和备案问题。
> 直接看 **[CLOUD_DEPLOYMENT.md](CLOUD_DEPLOYMENT.md)** —— 云端部署的唯一权威文档，含完整命令序列、
> 10 个真实踩坑、排障心法与运维说明。本文档侧重本地开发 / 通用 Docker 部署。

---

## 1. Docker 一键部署（最快）

### 前置条件

- Docker Engine 24+ / Docker Desktop，带 Compose v2.24+（支持 `env_file.required`）
- 一个 `.env` 文件（见下方「环境变量」）

### 默认启动（零依赖）

```bash
cp .env.example .env     # 填入至少一个模型 key 和 Tavily key
docker compose up -d --build
```

- 前端：http://localhost:8080
- 后端 API：经 nginx 反代在同源 `/research`、`/config` 等路径下，不直接暴露 8000
- 存储：SQLite checkpoint + 内存台账（**容器重启后历史任务会丢**）

自定义前端端口：

```bash
FRONTEND_PORT=9090 docker compose up -d --build
```

### 带 PostgreSQL（历史与证据跨重启保留）

```bash
cp .env.example .env     # 确认 key 已填
docker compose -f docker-compose.yml -f docker-compose.pg.yml up -d --build

# 首次部署必须建表（幂等，可重复执行）
docker compose -f docker-compose.yml -f docker-compose.pg.yml exec backend \
  python -m persistence.setup_postgres
```

PG override 会：

- 把 `CHECKPOINTER` / `JOB_STORE` 切成 `postgres`
- 用服务名 `postgres` 拼容器内 DSN（**宿主机 `.env` 里的 `POSTGRES_DSN` 不生效**）
- 起一个 `postgres:16-alpine` 容器，数据存在命名卷 `pgdata`

默认账号密码是 `postgres` / `devpass`，**只适合本地或内网**。公网部署务必在 `.env` 里改 `PG_USER` / `PG_PASSWORD` / `PG_DB`。

### 运维常用命令

```bash
# 查看状态与健康检查
docker compose ps

# 看日志（SSE/HITL 排查很有用）
docker compose logs -f backend
docker compose logs -f frontend

# 重启单个服务
docker compose restart backend

# 完全停止（PG 数据在 pgdata 卷里，不会丢）
docker compose down

# 停止并删数据卷（危险：历史全清）
docker compose down -v
```

---

## 2. 本地源码运行

适合开发调试，前后端各起一个进程。

### 后端

```bash
# 需要 uv（https://docs.astral.sh/uv/）
uv sync

# 方式 A：直接用启动脚本（推荐，会做事件循环兼容和 key 映射）
uv run python run_server.py --port 8000 --host 127.0.0.1

# 方式 B：裸 uvicorn（需自己设好环境变量）
uv run uvicorn application:app --host 127.0.0.1 --port 8000
```

### 前端

```bash
cd ui
npm ci
VITE_API_URL=http://127.0.0.1:8000 npm run dev -- --port 5173 --host 127.0.0.1
```

打开 http://127.0.0.1:5173 。

> Windows 上 `localhost` 会先试 IPv6 `::1`，后端只绑 IPv4 时会白等 8 秒甚至连不上。
> 所以前端显式写 `127.0.0.1`，不要写 `localhost`。

### 本地跑 PostgreSQL（可选）

```bash
# 只起数据库，不起应用
docker compose -f docker-compose.postgres.yml up -d
uv run python -m persistence.setup_postgres

# .env 里配：
#   CHECKPOINTER=postgres
#   JOB_STORE=postgres
#   POSTGRES_DSN=postgresql://postgres:devpass@127.0.0.1:5432/research
```

这份 compose 把数据绑在宿主机 `E:/DockerData/postgresql/pgdata`，与 Docker 部署用的命名卷 `pgdata` 是**两套独立数据**，别混用。

---

## 3. 环境变量

完整清单见 `.env.example`，这里只列部署相关的关键项。

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `APP_MODE` | `live` | `live` 走真实检索，`fixture` 用内置合成语料（不烧额度） |
| `LLM_PROVIDER` / `LLM_MODEL` | — | 模型供应端与模型名，如 `dashscope` / `qwen-plus` |
| `DASHSCOPE_API_KEY` | — | 阿里云百炼 key（live 模式必需） |
| `TAVILY_API_KEY` | — | 检索 key（live 模式必需） |
| `TAVILY_LIVE_ENABLED` | `false` | 必须显式 `true` 才发起真实检索 |
| `TAVILY_MAX_CALLS` | `0` | 单次运行调用上限，控制额度消耗 |
| `CHECKPOINTER` | `sqlite` | `sqlite` 或 `postgres` |
| `JOB_STORE` | `memory` | `memory`（进程内）或 `postgres`（跨重启） |
| `POSTGRES_DSN` | — | 本地源码模式用；**容器模式由 compose 覆盖** |
| `FEATURES_HUMAN_REVIEW` | `false` | 开人工复核闸门 |
| `AUTO_APPROVE_REVIEW` | `true` | 开 HITL 时设 `false` 才会真的停下来等人 |
| `FRONTEND_PORT` | `8080` | 宿主机映射端口（compose 用） |
| `PG_USER` / `PG_PASSWORD` / `PG_DB` | `postgres`/`devpass`/`research` | PG override 用 |

**模型 key 说明**：`run_server.py` 会把 Windows 系统变量 `SYSTEM_ALIYUN_APIKEY` 映射成 `DASHSCOPE_API_KEY`（仅进程内）。Docker 模式没有这个映射，必须直接写进 `.env`。

---

## 4. 部署后自检

```bash
# 1. 前端能打开
curl -I http://localhost:8080/

# 2. 经 nginx 反代的后端健康检查
curl http://localhost:8080/health
# 期望 {"status":"ok"}

# 3. 配置里 key 都识别到了
curl http://localhost:8080/config
# 期望 dashscope_configured:true, tavily_configured:true

# 4. 历史查询接口（PG 模式）
curl "http://localhost:8080/research/history?company=Notion"
```

如果 `/config` 里 `dashscope_configured` 是 `false`，说明 key 没传进容器：检查 `.env` 是否在项目根目录、是否填了对应变量。

---

## 5. 常见问题

**Q：容器起来但前端白屏 / 请求 404**
A：前端请求走同源相对路径，依赖 nginx 反代。确认用的是 `docker-compose.yml` 里的 frontend 服务（不是旧的 node dev server），且 `ui/nginx.conf` 被正确 COPY。

**Q：SSE 进度卡住不动，只在结束时一次性显示**
A：nginx 必须配 `proxy_buffering off`。确认用的是本仓库的 `ui/nginx.conf`。

**Q：`docker compose up` 报 `env_file` 格式错误**
A：Compose 版本太老（< v2.24），不支持 `required: false`。把 `docker-compose.yml` 里的 `env_file` 改成简单的 `- .env`，并保证 `.env` 存在。

**Q：`state completed but no report`**
A：查 backend 日志。多数是 key 没配或额度用尽，报告生成失败但任务状态已推进。

**Q：HITL 开着但没弹出审批面板**
A：要同时满足 `FEATURES_HUMAN_REVIEW=true` **且** `AUTO_APPROVE_REVIEW=false`，两个都要在 `.env` 里设，然后重建容器（`docker compose up -d --build --force-recreate`）。

**Q：想直接调后端 API 排查**
A：临时在 `docker-compose.yml` 的 backend 服务下加 `ports: ["8000:8000"]`，或用 `docker compose exec backend curl ...` 在容器内访问。

---

## 6. 架构速览

```
浏览器
  │  http://localhost:8080
  ▼
nginx (cra-frontend) ──静态── React 构建产物
  │  反代 /research /config /chat /generate-pdf /health ...
  ▼  (关 SSE buffering)
FastAPI (cra-backend) ──► LangGraph 主图 + 4 栏目并行子图
  │
  ├──► Tavily 检索 + DashScope 模型
  └──► SQLite / Postgres（checkpoint + 任务台账 + 报告 + 证据原文）
```

更详细的节点与数据流见 `docs/figures/architecture.png` 和 `docs/figures/query-flow.png`。
