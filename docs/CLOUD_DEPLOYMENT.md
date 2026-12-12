# 云端部署指南（国内云服务器）

**这是云端部署的唯一权威文档**，由一次真实部署（2026-12-12，阿里云 ECS）整理而成：
包含完整命令序列、按时间顺序踩过的每个坑、排障心法，以及部署后的运维与性能说明。

- 本地开发 / 通用 Docker 部署 → 看 [DEPLOYMENT.md](DEPLOYMENT.md)
- 环境变量完整清单 → `.env.example`
- 架构图 → `docs/figures/architecture.png`、`docs/figures/query-flow.png`

> 所有密钥只从 `.env` 读取，`.env` 已被 `.gitignore` 和 `.dockerignore` 排除，不会进仓库或镜像。
> **本文档不含任何真实密钥**，命令里的 `<...>` 都需替换成你自己的值。

---

## 0. 为什么不能直接用标准部署流程

在国内云服务器上，这三件事基本都会卡住：

| 卡点 | 表现 |
|---|---|
| GitHub 直连不通 | `git clone` 超时或 `HTTP2 framing layer` 报错 |
| 海外镜像仓库极慢 | DockerHub / ghcr.io 约 20KB/s，一个 43MB 镜像要半小时 |
| 80 端口需备案 | 未备案对外 Web 服务会被拦截 |

所以本项目为国内服务器准备了一条**绕开这三坑**的路径：

```
本地：打包源码 + 本地构建前端产物 + 准备 .env
  ↓ scp 上传（总共约 31MB）
服务器：只拉 nginx 小镜像，后端镜像本地构建，前端产物直接挂载
  ↓
控制台：放行 8080
```

核心文件 **`docker-compose.cloud.yml`** 就是为此存在：后端用已构建的镜像，前端用 `nginx:1.27-alpine` 只读挂载 `/root/ui-dist`，**不在服务器上跑 `npm run build`**。

---

## 1. 完整部署步骤（可照着做）

### 阶段 A：本地准备（Windows / Git Bash）

```bash
cd F:/HeimaDailyRecap/PJ/PJ06

# 1) 打包源码，排除 .git / .venv / node_modules（142M → 30M）
tar -czf cra-deploy.tar.gz \
  --exclude='company-research-agent/.git' \
  --exclude='company-research-agent/.venv' \
  --exclude='company-research-agent/ui/node_modules' \
  --exclude='company-research-agent/ui/dist' \
  --exclude='company-research-agent/evals/cache' \
  company-research-agent

# 2) 本地构建前端生产版
#    关键：VITE_API_URL="" 让前端请求走同源相对路径，交给 nginx 反代，
#    浏览器只暴露一个端口，不需要配 CORS。
cd company-research-agent/ui
VITE_API_URL="" npm run build
tar -czf /tmp/ui-dist.tar.gz -C dist .      # 约 1MB
cd ../..

# 3) 准备 .env（内容见第 4 节，填好你自己的两个 key）

# 4) 上传三个文件
scp cra-deploy.tar.gz  root@<公网IP>:/root/
scp /tmp/ui-dist.tar.gz root@<公网IP>:/root/
scp .env.server         root@<公网IP>:/root/.env.server
```

### 阶段 B：服务器配置

```bash
# 1) 解压
cd /root
tar -xzf cra-deploy.tar.gz
mkdir -p /root/ui-dist && tar -xzf ui-dist.tar.gz -C /root/ui-dist
cd /root/company-research-agent
cp /root/.env.server .env

# 2) 修 Docker 镜像源（一次性）
#    中科大源 docker.mirrors.ustc.edu.cn 已关停，必须换掉。
cp /etc/docker/daemon.json /etc/docker/daemon.json.bak 2>/dev/null
cat > /etc/docker/daemon.json <<'EOF'
{
  "registry-mirrors": ["https://docker.1ms.run", "https://docker.xuanyuan.me"]
}
EOF
systemctl daemon-reload && systemctl restart docker

# 更优解：用阿里云专属镜像加速器（控制台 → 容器镜像服务 → 镜像加速器），
# 把上面 JSON 里的地址换成你的 https://xxxxxx.mirror.aliyuncs.com

# 3) 构建后端镜像（不能跳过！cloud 编排引用的是这个镜像名）
docker build -t company-research-agent-backend:latest -f Dockerfile .

# 4) 修权限：容器以 appuser(uid 1000) 运行，挂载目录属主必须匹配
chown -R 1000:1000 data reports

# 5) 启动
docker compose -f docker-compose.cloud.yml up -d
docker compose -f docker-compose.cloud.yml ps
```

### 阶段 C：阿里云控制台（网页）

> ECS 控制台 → 实例 → 安全组 → 入方向 → 手动添加：

| 字段 | 值 |
|---|---|
| 授权策略 | 允许 |
| 协议类型 | **自定义 TCP**（不要选「Web HTTP 流量访问」，那个锁死 80） |
| 访问来源 | `0.0.0.0/0` |
| 端口范围 | `8080/8080` |
| 描述 | `公司调研系统 Web 端口`（可选） |

⚠️ **不要用 80 端口**：国内服务器 80 对外提供 Web 服务需要 ICP 备案，8080 不用。

### 阶段 D：验证

```bash
curl http://localhost:8080/health       # {"status":"ok"}
curl http://localhost:8080/config       # dashscope_configured / tavily_configured 都为 true
curl -I http://<公网IP>:8080/           # HTTP 200（从外部机器测）
docker logs cra-backend --tail 50       # 排障第一现场
```

最后做一次端到端验证（会消耗检索额度）：

```bash
curl -X POST http://<公网IP>:8080/research \
  -H 'Content-Type: application/json' -d '{"company":"Notion"}'
# 拿到 job_id 后轮询
curl http://<公网IP>:8080/research/<job_id>
curl http://<公网IP>:8080/research/<job_id>/report
```

实跑结果：约 35～63 秒 `completed`，报告 7000～8500 字符，引用编号 `[n]` 齐全。

---

## 2. 架构与文件分工

```
浏览器 ── http://<公网IP>:8080
  ▼
nginx (cra-frontend, :80→:8080)
  ├─ 静态：/root/ui-dist（只读挂载，本地构建的 React 产物）
  └─ 反代：/research /config /chat /generate-pdf /health ... → backend:8000
            （SSE 必须 proxy_buffering off）
  ▼
FastAPI (cra-backend) ──► LangGraph 主图 + 4 栏目并行子图
  ├─► Tavily 检索 + DashScope 模型
  └─► SQLite + 内存台账（默认；PG 见 DEPLOYMENT.md）
```

| 文件 | 作用 |
|---|---|
| `Dockerfile` | 后端镜像：Python 3.11 + **pip 清华源**装依赖、非 root、健康检查 |
| `ui/Dockerfile` | 前端镜像（标准部署用）；**云端路径不用它** |
| `ui/nginx.conf` | SPA 回退 + API 反代 + SSE 关缓冲 |
| `docker-compose.yml` | 标准部署（本地/海外），会 build 两个镜像 |
| **`docker-compose.cloud.yml`** | **国内云端部署**：后端用已构建镜像、前端 nginx 挂 dist |
| `docker-compose.pg.yml` | 可选 PG override（叠加在标准 compose 上） |
| `docker-compose.postgres.yml` | 本地开发用 PG 容器（数据绑宿主机，与上面两套独立） |

---

## 3. 环境变量（部署关键项）

`.env` 放在**项目根目录**，云端 compose 通过 `env_file` 读取。

| 变量 | 云端示例 | 说明 |
|---|---|---|
| `APP_MODE` | `live` | `fixture` 用内置合成语料，不烧额度 |
| `LLM_PROVIDER` / `LLM_MODEL` | `dashscope` / `qwen-plus` | 模型供应端与模型名 |
| `DASHSCOPE_API_KEY` | `<你的百炼key>` | live 模式必需 |
| `TAVILY_API_KEY` | `<你的Tavilykey>` | live 模式必需 |
| `TAVILY_LIVE_ENABLED` | `true` | 必须显式 true 才发起真实检索 |
| `TAVILY_MAX_CALLS` | `16` | **单次运行硬上限**，控制额度 |
| `CHECKPOINTER` | `sqlite` | `postgres` 可跨重启 |
| `JOB_STORE` | `memory` | `postgres` 才能让历史与证据落库 |
| `FEATURES_HUMAN_REVIEW` | `false` | 开人工复核闸门 |
| `AUTO_APPROVE_REVIEW` | `true` | 开 HITL 时设 `false` 才会真停下来等人 |
| `FRONTEND_PORT` | `8080` | 宿主机映射端口 |

> `run_server.py` 会把 Windows 用户变量 `SYSTEM_ALIYUN_APIKEY` 映射成 `DASHSCOPE_API_KEY`（仅进程内）。
> **Docker 模式没有这个映射**，必须直接写进 `.env`。

用 `/config` 接口确认 key 有没有进容器：返回里 `dashscope_configured` / `tavily_configured` 应都是 `true`。

---

## 4. 踩坑清单（真实部署按时间顺序）

每个坑都写了「现象 → 判断依据 → 解决方法」，下次遇到直接对照。

| # | 步骤 | 现象 | 判断依据 | 解决 |
|---|---|---|---|---|
| 1 | 登录服务器 | `Permission denied (publickey,password)`；本地没有 paramiko / sshpass，pip 源也不通 | `ssh -V` 显示 OpenSSH 可用，22 端口通 | 用 OpenSSH 的 `SSH_ASKPASS` 机制传密码；或给服务器加 SSH 公钥免密 |
| 2 | 拉代码 | `RPC failed; curl 16 Error in the HTTP2 framing layer`，改 HTTP/1.1 后变 `github.com:443 Connection timed out` | 国内直连 GitHub 不通；`http.version` 只解决 HTTP/2，解决不了连不上 | **本地打包 scp 上传**，不要在服务器 clone |
| 3 | 配密钥 | 服务器没有 `.env`（被 gitignore 排除） | `/config` 显示哪些 key 已配置 | 本地生成后 scp，放到项目根目录 |
| 4 | 构建镜像 | `lookup docker.mirrors.ustc.edu.cn: no such host` | `cat /etc/docker/daemon.json` 显示配的是**已关停的中科大源** | 换 `docker.1ms.run` / 阿里云专属加速器，`systemctl daemon-reload && restart docker` |
| 5 | 后端构建 | `ghcr.io/astral-sh/uv` 下载 20KB/s，11 分钟才 11MB | 日志 sha256 进度几乎不动；registry-mirrors **只加速 DockerHub，不加速 ghcr.io** | Dockerfile 删掉 `COPY --from=ghcr.io/...`，依赖改 `pip install -i 清华源`；CMD/healthcheck 从 `/app/.venv/bin/python` 改回 `python` |
| 6 | 前端构建 | `node:20-alpine` 43MB 同样 20KB/s，14 分钟才 17MB | 后端镜像已成功（23s），只有 node 镜像卡住 | **本地构建 dist（1MB）上传**，nginx 只读挂载；`nginx:1.27-alpine` 几秒拉完 |
| 7 | 编排 | 标准 compose 会让前端再次 build，重新卡住 | — | 改用 `docker-compose.cloud.yml` |
| 8 | 公网访问 | `localhost:8080` 正常，公网 502；**服务器自己 curl 公网 IP 也超时** | `ss -tlnp` 显示 8080 已监听、firewalld 未运行 → 不是本机防火墙 | **阿里云安全组**入方向放行 8080 |
| 9 | 真实调研 | 立刻 `failed`：`sqlite3.OperationalError: attempt to write a readonly database` | 容器非 root (uid 1000)，挂载目录属主是打包带来的 `197609:197121` | `chown -R 1000:1000 data reports` 后重启后端 |
| 10 | 状态判断 | `status: processing, current_step: route` 长时间不变，以为卡死 | 日志里 Tavily / DashScope 都返回 200，正在跑竞品两阶段检索 | **看日志别只看 status**，`current_step` 更新有延迟 |

---

## 5. 排障心法

1. **先看日志，别猜**：`docker logs cra-backend` 几乎能定位所有后端问题。
2. **分层判断网络**：`localhost` 通但公网不通 → 安全组/防火墙；`localhost` 都不通 → 容器没起或端口没监听。
3. **下载卡住看进度数字**：日志 sha256 行的 `x MB / y MB` 加时间，能区分「慢」和「死」。
4. **国内三大坑**：GitHub 拉不动 → 本地打包；DockerHub/ghcr.io 慢 → 镜像源 + 避开 ghcr.io；80 要备案 → 用 8080。
5. **权限看 uid**：容器非 root 时，宿主机挂载目录属主要与容器用户 uid 一致（本项目是 1000）。
6. **`status` 会滞后**：`processing` 不等于卡死，配合日志里的外部 API 200 判断。
7. **`/config` 是配置探针**：key 没进容器、key 填错，第一时间在这里暴露。

---

## 6. 运维命令

```bash
cd /root/company-research-agent
C="docker compose -f docker-compose.cloud.yml"

$C ps                      # 状态与健康检查
$C logs -f backend          # 后端日志（SSE / HITL 排查）
$C logs -f frontend         # nginx 访问日志
$C restart backend          # 重启单个服务
$C down                     # 停止（数据在挂载目录里，不丢）

# 改了后端代码后重新构建
docker build -t company-research-agent-backend:latest -f Dockerfile .
$C up -d --force-recreate

# 改了前端后：本地重新 build → 重新打包上传 → 解压覆盖 /root/ui-dist
# （nginx 是只读挂载，覆盖文件即生效，不用重启容器）
```

---

## 7. 部署后的常见疑问

**Q：一次调研要 35～63 秒，是不是服务器慢？**
A：不是。一次完整调研约 **11 次 Tavily 检索 + 11 次模型调用**，二十多次外部网络往返累加就是这个量级。基础是 4 次（四个栏目各一次），多出来的是两类主动加搜：

- **证据不足补搜**：某栏目材料不够会换说法再搜一轮（`refined round 1`），属于自纠正回路
- **竞品两阶段检索**：行业栏目先认出竞品名单，再对前 3 个竞品各搜一次（`MAX_COMPETITORS=3`，设 0 可关）

整体由 `TAVILY_MAX_CALLS` 硬上限兜底，日志里 `budget=7/16` 就是在计数。想更快可以调小 `TAVILY_MAX_CALLS` 或 `MAX_COMPETITORS`，代价是证据覆盖变少。

**Q：为什么"感觉"特别慢？**
A：主要是**中间没有反馈**。`application.py` 用 `astream(stream_mode="updates")`，只在主图节点完成时推进度；`research` 是 Orchestrator 子图，把 4 个栏目的全部检索和模型调用包在里面，整个子图跑完才算一个节点。实测 SSE 流：

```
+ 0.2s   progress route
+63.1s   progress briefing     ← 中间 63 秒零事件
+63.2s   complete
```

nginx 的 SSE 缓冲已关（`proxy_buffering off`），不是网关问题。要改善体感，可让子图每完成一个栏目就推一次进度事件，或前端加动态状态提示——总耗时不变，但不会像卡死。

**Q：容器重启后历史任务没了？**
A：默认 SQLite + 内存台账，符合预期。要持久化得叠加 PG（见 [DEPLOYMENT.md](DEPLOYMENT.md) 的 PG 章节）。

**Q：SSE 进度只在结束时一次性出现？**
A：确认用的是仓库里的 `ui/nginx.conf`，其中 `location /research/` 必须 `proxy_buffering off`。

**Q：HITL 开着但没弹审批面板？**
A：需同时 `FEATURES_HUMAN_REVIEW=true` **且** `AUTO_APPROVE_REVIEW=false`，然后 `up -d --force-recreate`。

**Q：`docker compose` 报 `env_file` 格式错误？**
A：Compose 版本太老（< v2.24）不支持 `required: false`，把 `env_file` 改成简单的 `- .env` 并保证文件存在。

---

## 8. 已知限制

- 默认 `JOB_STORE=memory`，重启后历史任务、报告、证据原文都会丢；`evidence` 能力需要 PG 才落库。
- 后端 8000 端口不对外暴露，只经 nginx 反代；要直接调试需临时加 `ports`。
- 云端 compose 依赖后端镜像名 `company-research-agent-backend:latest`，重新部署必须先 `docker build`（第 1 节阶段 B 第 3 步）。
- 前端产物由本地构建后上传，**服务器上改前端代码不会自动生效**。
