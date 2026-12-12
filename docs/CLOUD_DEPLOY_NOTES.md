# 云服务器部署实战记录（2026-12-12 阿里云 ECS 实跑）

这份文档记录**一次真实部署中按时间顺序遇到的每个问题、判断依据和解决方法**。
目的是下次自己部署时能照着排查，不用问 AI。

环境：阿里云 ECS（Alibaba Cloud Linux / root），公网 `47.111.129.254`，Docker 29.10.2 + Compose v5.8.1。
最终访问地址：`http://47.111.129.254:8080`。

---

## 全流程与踩坑清单

| # | 步骤 | 实际遇到的现象 | 判断依据 | 解决方法 |
|---|---|---|---|---|
| 1 | 登录服务器 | 本地 `ssh` 报 `Permission denied (publickey,password)`；`paramiko` / `sshpass` / `expect` 都没有，pip 装不上（源不通） | `ssh -V` 显示 OpenSSH 10.3 可用，22 端口通 | 用 OpenSSH 自带的 `SSH_ASKPASS` 机制：写个只 echo 密码的脚本，`SSH_ASKPASS=... SSH_ASKPASS_REQUIRE=force DISPLAY=:0 ssh ...` |
| 2 | 拉代码 | `git clone` 报 `RPC failed; curl 16 Error in the HTTP2 framing layer`，改 HTTP/1.1 后变成 `Failed to connect to github.com port 443: Connection timed out` | 国内服务器直连 GitHub 443 不通；`http.version HTTP/1.1` 只解决 HTTP/2 问题，解决不了连不上 | 放弃在服务器 clone：**本地打包 → scp 上传**。<br>`tar -czf` 排除 `.git`/`.venv`/`node_modules`，142M → 30M |
| 3 | 配密钥 | 服务器没有 `.env`（`.gitignore` 排除，包里不含） | `/config` 会显示哪些 key 已配置 | 本地生成 `.env.server`（从 Windows 用户环境变量读 key），`scp` 到项目目录并改名为 `.env` |
| 4 | 构建镜像 | `failed to resolve source metadata for docker.io/library/python:3.11-slim: ... lookup docker.mirrors.ustc.edu.cn: no such host` | `cat /etc/docker/daemon.json` 显示配的是**中科大源，已关停** | 换成可用公共源 `docker.1ms.run` / `docker.xuanyuan.me`，`systemctl daemon-reload && systemctl restart docker`。更优解是用**阿里云专属镜像加速器**（控制台 → 容器镜像服务 → 镜像加速器） |
| 5 | 后端构建 | 换了源仍卡：`ghcr.io/astral-sh/uv:0.8.15` 下载 20KB/s，11 分钟才 11MB | 日志里 sha256 进度几乎不动；registry-mirrors **只加速 DockerHub，不加速 ghcr.io** | 改 Dockerfile：删掉 `COPY --from=ghcr.io/...`，依赖改用 `pip install -i https://pypi.tuna.tsinghua.edu.cn/simple`（清华源），CMD/healthcheck 同步从 `/app/.venv/bin/python` 改回 `python` |
| 6 | 前端构建 | `node:20-alpine` 43MB 同样 20KB/s，14 分钟才 17MB | 后端镜像已构建成功（23s），只有 node 镜像卡住 | **不在服务器构建前端**：本地 `VITE_API_URL="" npm run build` → 打包 `dist`（1MB）→ 上传 → nginx 容器只读挂载。nginx:1.27-alpine 几秒就拉完 |
| 7 | 编排 | 标准 `docker-compose.yml` 会让前端再次 build | — | 新增 `docker-compose.cloud.yml`：backend 直接用已构建镜像，frontend 用 nginx 镜像挂 `/root/ui-dist` + `ui/nginx.conf` |
| 8 | 公网访问 | 服务器 `curl localhost:8080` 正常，但公网访问 502；**服务器自己 `curl 47.111.129.254:8080` 也超时** | `ss -tlnp` 显示 8080 已监听、firewalld 未运行 → 不是本机防火墙，是**阿里云安全组** | 控制台 → ECS → 安全组 → 入方向 → 手动添加：**允许 / 自定义 TCP / 0.0.0.0/0 / 8080/8080** |
| 9 | 真实调研 | 发起 `/research` 立刻 `failed`，日志 `sqlite3.OperationalError: attempt to write a readonly database` | 容器以非 root 用户 `appuser`(uid 1000) 运行；挂载的 `data/` 属主是 `197609:197121`（从 Windows 打包带来的 ID） | 服务器上 `chown -R 1000:1000 data reports`，重启后端 |
| 10 | 状态误判 | 轮询看到 `status: processing, current_step: route` 长时间不变，以为卡死 | 日志里 Tavily / DashScope 都返回 200，正在跑竞品两阶段检索（Obsidian/Coda/Confluence），`current_step` 更新有延迟 | **看日志而不是只看 status**；最终 `completed`，报告 7252 字符 |

> 关于第 8 步的端口选择：**不要用 80**。国内服务器 80 端口对外提供 Web 服务需要 ICP 备案，未备案会被拦截。8080 不用备案。

---

## 最终可用的部署命令序列（国内服务器推荐路径）

```bash
# === 本地（Windows / Git Bash）===
# 1. 打包源码，排除大文件
tar -czf cra-deploy.tar.gz \
  --exclude='company-research-agent/.git' \
  --exclude='company-research-agent/.venv' \
  --exclude='company-research-agent/ui/node_modules' \
  company-research-agent

# 2. 构建前端生产版（空 API 地址 → 同源相对路径，交给 nginx 反代）
cd company-research-agent/ui && VITE_API_URL="" npm run build
tar -czf /tmp/ui-dist.tar.gz -C dist .
cd ../..

# 3. 上传
scp cra-deploy.tar.gz root@<公网IP>:/root/
scp /tmp/ui-dist.tar.gz root@<公网IP>:/root/
scp .env.server root@<公网IP>:/root/company-research-agent/.env   # 注意先解压
```

```bash
# === 服务器 ===
# 4. 解压
cd /root
tar -xzf cra-deploy.tar.gz
mkdir -p /root/ui-dist && tar -xzf ui-dist.tar.gz -C /root/ui-dist
cd /root/company-research-agent

# 5. 修 Docker 镜像源（一次性）
cp /etc/docker/daemon.json /etc/docker/daemon.json.bak
cat > /etc/docker/daemon.json <<'EOF'
{
  "registry-mirrors": ["https://docker.1ms.run", "https://docker.xuanyuan.me"]
}
EOF
systemctl daemon-reload && systemctl restart docker

# 6. 权限：容器用 uid 1000，挂载目录属主必须匹配
chown -R 1000:1000 data reports

# 7. 启动（cloud 编排：后端镜像 + nginx 挂载前端产物）
docker compose -f docker-compose.cloud.yml up -d
docker compose -f docker-compose.cloud.yml ps
```

```bash
# === 阿里云控制台（网页）===
# 8. 安全组入方向放行 8080/8080（自定义 TCP，0.0.0.0/0）
```

```bash
# === 验证 ===
curl http://localhost:8080/health          # {"status":"ok"}
curl http://localhost:8080/config          # dashscope_configured / tavily_configured 都为 true
curl http://<公网IP>:8080/                 # 从外部访问
docker logs cra-backend --tail 50          # 排障第一现场
```

---

## 排障心法（下次自己来）

1. **先看日志，别猜**：`docker logs cra-backend` 几乎能定位所有后端问题。
2. **分层判断网络**：`localhost` 通但公网不通 → 安全组/防火墙；`localhost` 都不通 → 容器没起或端口没监听。
3. **下载卡住看进度数字**：sha256 行里的 `x MB / y MB` 加时间，能立刻区分「慢」和「死」。
4. **国内服务器三大坑**：GitHub 拉不动、DockerHub/ghcr.io 慢、80 端口要备案。分别对应：本地打包上传、镜像源 + 避开 ghcr.io、用 8080。
5. **权限问题看 uid**：容器非 root 时，宿主机挂载目录属主要与容器用户 uid 一致（这里是 1000）。
6. **`status` 字段会滞后**：`processing` 不等于卡死，配合日志里的外部 API 200 判断。

---

## 本次为云服务器做的文件改动

| 文件 | 改动 |
|---|---|
| `Dockerfile` | 去掉 ghcr.io 的 uv 镜像，改用 pip + 清华源；CMD/healthcheck 不再用 `.venv/bin/python` |
| `docker-compose.yml` | healthcheck 同步改为 `python` |
| `docker-compose.pg.yml` / `docs/DEPLOYMENT.md` | 建表命令去掉 `.venv/bin/python` |
| `docker-compose.cloud.yml` | **新增**：国内服务器简化编排，前端不 build、nginx 直接挂载已上传的 dist |
