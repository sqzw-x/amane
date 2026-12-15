# syntax=docker/dockerfile:1
# Amane 元数据管理服务

# --- 前端构建阶段 ---
# 前端产物与架构无关: 固定在建构机架构上跑, 否则 arm64 那一路要在 QEMU 下跑 node,
# 会以 Illegal instruction 崩溃或静默挂死.
FROM --platform=$BUILDPLATFORM node:26-slim AS web-builder
WORKDIR /app/web
RUN npm install -g pnpm@11
# pnpm-workspace.yaml 含 allowBuilds; 必须在 install 前拷入, 否则 ERR_PNPM_IGNORED_BUILDS
COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY web/ .
RUN pnpm build

# --- Python 依赖阶段 ---
# 基础镜像不带解释器: 解释器与桌面端、CI 一样由 uv 托管安装, SQLite 版本随托管解释器固定, 不随基础镜像变化.
# 不用 alpine: onnxruntime 没有 musllinux wheel, glibc 才是要的.
FROM debian:trixie-slim AS base
WORKDIR /app
# uv 下载解释器与 wheel 都走 HTTPS, 裸 debian 没有根证书.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv
# 托管解释器落在 /opt/python, 与 .venv 是两个目录; 最终阶段 FROM base, 两者都留在镜像里.
ENV UV_PYTHON_INSTALL_DIR=/opt/python

COPY pyproject.toml uv.lock README.md .python-version ./
# 版本取自 .python-version; 放在 COPY src 之前, 源码变动不会让这一层失效.
RUN uv python install
COPY src ./src
RUN uv sync --no-dev --frozen --no-editable

# --- 最终镜像 ---
FROM base
# libstdc++6: onnxruntime 动态链接 libstdc++, 裸 debian 不带.
# libgomp1: 超分二进制的运行时依赖, Real-ESRGAN 与 waifu2x 都动态链接 libgomp.
# postgresql-client: r18.dev dump 导入走 psql -f 子进程 (见 docs/dev/crawlers.md). 不配 r18 时无害.
# tzdata: 定时任务按本地时区触发, 不靠上游包顺带装上.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates libstdc++6 libgomp1 postgresql-client tzdata \
    && rm -rf /var/lib/apt/lists/*
COPY alembic.ini ./
COPY --from=web-builder /app/web/dist ./web/dist

EXPOSE 8000
VOLUME ["/data", "/media"]

ENV AMANE_DATA_DIR=/data
ENV AMANE_LOG_DIR=/data/logs
# .venv/bin/python 是指向 /opt/python 的符号链接, 因此 python 解析到托管解释器.
ENV PATH="/app/.venv/bin:$PATH"
ENV UV_NO_SYNC=1

CMD ["python", "-m", "amane.server"]
