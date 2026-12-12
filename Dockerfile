# 后端镜像：Python 3.11 + uv 锁文件安装依赖。
# 只装依赖、不装项目本身（evals/docs 被 .dockerignore 排除），代码靠 COPY 进 /app，
# 直接在 /app 下运行，`import graph / capabilities / persistence` 自然可解析。
FROM python:3.11-slim AS backend

# 从官方镜像 copy uv，避免镜像里再装一遍 curl/wget
COPY --from=ghcr.io/astral-sh/uv:0.8.15 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_NO_CACHE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

# 依赖层：只有锁文件/清单变化才重装
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# 代码层：拷全部顶层包，不能只拷 backend/ 和 application.py
COPY application.py run_server.py ./
COPY backend/ ./backend/
COPY graph/ ./graph/
COPY capabilities/ ./capabilities/
COPY config/ ./config/
COPY persistence/ ./persistence/
COPY static/ ./static/


RUN mkdir -p reports data

# 非 root 运行
RUN useradd -m -u 1000 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

# .venv/bin/python 才是装了依赖的解释器；不要裸用 python
CMD ["/app/.venv/bin/python", "-m", "uvicorn", "application:app", "--host", "0.0.0.0", "--port", "8000"]
