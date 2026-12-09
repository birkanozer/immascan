# Build from the repo root: docker buildx bake core   (or: docker build -f docker/Dockerfile .)

# Digests pin the multi-arch index; bump them deliberately.
FROM oven/bun:1.4.2@sha256:9114c058aeae42162ee16dd5084b95fe9473970bb6bcb5b232ab1630f0546895 AS web
WORKDIR /web
COPY apps/web/package.json apps/web/bun.lock ./
RUN bun install --frozen-lockfile
COPY apps/web/ ./
RUN bun run build

FROM python:3.14-slim-trixie@sha256:38252129834048ebaf378a26f982717f92dc6328708291e8638eb3d9c5940e58 AS venv
COPY --from=ghcr.io/astral-sh/uv:0.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af /uv /usr/local/bin/uv
# the timeout is for arm64 builds under qemu, where python start-up is slow
ENV UV_PYTHON_DOWNLOADS=0 UV_COMPILE_BYTECODE=1 UV_COMPILE_BYTECODE_TIMEOUT=900 UV_LINK_MODE=copy
WORKDIR /app
# the workspace needs every member's pyproject to resolve, but only the api gets installed
COPY pyproject.toml uv.lock .python-version ./
COPY apps/model-runner/pyproject.toml apps/model-runner/
COPY apps/api/pyproject.toml apps/api/
COPY apps/api/src apps/api/src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package immascan-api

FROM python:3.14-slim-trixie@sha256:38252129834048ebaf378a26f982717f92dc6328708291e8638eb3d9c5940e58
RUN apt-get update \
    && apt-get install -y --no-install-recommends libvips42t64 sane-utils sane-airscan libimage-exiftool-perl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin immascan \
    && mkdir /data && chown immascan:immascan /data
COPY --from=venv /app/.venv /app/.venv
COPY --from=web /web/out /app/web
# the host updater (deploy/immascan-update.sh) extracts this, so the compose file always matches the image
COPY deploy/compose.yaml /app/deploy/compose.yaml
# late, so a new version does not bust the apt and dependency layers
ARG IMMASCAN_VERSION=dev
LABEL org.opencontainers.image.version=$IMMASCAN_VERSION
ENV IMMASCAN_VERSION=$IMMASCAN_VERSION \
    PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    IMMASCAN_DATA=/data \
    IMMASCAN_WEB_DIR=/app/web \
    IMMASCAN_PORT=8470 \
    IMMASCAN_LOG_LEVEL=info \
    IMMASCAN_TRUSTED_PROXIES=
USER 10001
VOLUME /data
EXPOSE 8470
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"IMMASCAN_PORT\"]}/api/health', timeout=4)"]
# exec form would not expand the env; no trusted proxies by default, so X-Forwarded-* is ignored
CMD ["sh", "-c", "exec uvicorn immascan_api.main:app --host 0.0.0.0 --port \"$IMMASCAN_PORT\" --log-level \"$IMMASCAN_LOG_LEVEL\" --proxy-headers --forwarded-allow-ips \"$IMMASCAN_TRUSTED_PROXIES\""]
