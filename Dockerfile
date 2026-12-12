# 后端镜像：Python 3.11 + uv 锁文件安装依赖。
# 只装依赖、不装项目本身（evals/docs 被 .dockerignore 排除），代码靠 COPY 进 /app，
# 直接在 /app 下运行，`import graph / capabilities / persistence` 自然可解析。
FROM python:3.11-slim AS backend

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# 依赖层：用 pip + 国内镜像装，避免依赖 ghcr.io 的 uv 镜像
# （国内拉 ghcr.io 极慢，曾卡在 20KB/s；DockerHub 走 registry-mirrors 快得多）
COPY pyproject.toml README.md ./
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple \
      fastapi==0.121.2 langchain==1.3.9 langchain-openai==1.2.1 \
      langchain-google-genai==3.0.3 langchain-community==0.4.1 \
      langgraph==1.2.22 langgraph-checkpoint-sqlite==3.1.3 \
      "langgraph-checkpoint-postgres>=3.2,<4" "psycopg[binary,pool]>=3.2" \
      pymongo==4.18.2 reportlab==4.5.0 tavily-python==0.7.24 \
      "uvicorn[standard]==0.38.0" python-dotenv==1.2.2 httpx==0.28.1 \
      pydantic==2.14.3 PyYAML==6.0.3 certifi==2026.10.19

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

CMD ["python", "-m", "uvicorn", "application:app", "--host", "0.0.0.0", "--port", "8000"]
