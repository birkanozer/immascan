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

# SFace (Apache-2.0, OpenCV Zoo), MI-GAN (MIT), DINOv2 ViT-S/14 with registers (Apache-2.0, the
# onnx-community 8-bit export), PP-OCRv3 English text detection and recognition (Apache-2.0,
# PaddleOCR; RapidOCR's ONNX export) and our orientation classifiers (release assets of this repo,
# models/orientation/MODEL_CARD.md; v2 is a head on that DINOv2 file) are fetched here and not
# kept in the repo. The sha256 values below are plain on purpose: they pin the files (also in
# weights/SOURCES.md and scripts/dev_models.sh), and the API checks the weights' hash again at
# run time. The SFace, MI-GAN, DINOv2 and PaddleOCR licences ask for their text to travel with the weights:
# fetched from a pinned commit.
FROM python:3.14-slim-trixie@sha256:38252129834048ebaf378a26f982717f92dc6328708291e8638eb3d9c5940e58 AS weights
RUN mkdir /weights && python - <<'EOF'
import hashlib, urllib.request
sface = "https://github.com/opencv/opencv_zoo/raw/26cc381e/models/face_recognition_sface/"
migan = "https://huggingface.co/andraniksargsyan/migan/resolve/406830d0fa60666da0071c342ad2fbc8f30c5c64/"
migan_repo = "https://github.com/Picsart-AI-Research/MI-GAN/raw/2b793c5ece43f4253e32d4afc257120a5deed6f5/"
dino = "https://huggingface.co/onnx-community/dinov2-with-registers-small/resolve/ec7abea1a8757ec4f9f7b26399d31234ffaa6e6a/onnx/"
dino_repo = "https://raw.githubusercontent.com/facebookresearch/dinov2/7764ea0f912e53c92e82eb78a2a1631e92725fc8/"
rapidocr = "https://huggingface.co/SWHL/RapidOCR/resolve/1cfba2e90fc938db55889873735088de210cc173/"
paddle_repo = "https://raw.githubusercontent.com/PaddlePaddle/PaddleOCR/5cf92330404ea5860077b488557bdce2268e980e/"
ours = "https://github.com/birkanozer/immascan/releases/download/"
files = [  # (url, name here, sha256)
    (sface + "face_recognition_sface_2021dec.onnx", "face_recognition_sface_2021dec.onnx",
     "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
    (sface + "LICENSE", "face_recognition_sface_2021dec.LICENSE",
     "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"),
    (migan + "migan_pipeline_v2.onnx", "migan_pipeline_v2.onnx",
     "6f1f3530a1a2324b19752018ce756088b07973cda8d7d890034ace5c8a48c40b"),
    (migan_repo + "LICENSE-WEIGHTS", "migan_pipeline_v2.LICENSE",
     "674e33456b8d03693b84ab305aa7372d93c91e68b234651b0adad106d518e6eb"),
    (dino + "model_quantized.onnx", "dinov2_with_registers_small_quantized.onnx",
     "d7d5064eb17fd64cc6d1823198939180dd0ee7d274f78a12b9d6463037afacf9"),
    (dino_repo + "LICENSE", "dinov2_with_registers_small_quantized.LICENSE",
     "600cc67cc4cb2f5ea317dcfc687ad1c74dc4bec8782bbe9db0afd83513b935b7"),
    (rapidocr + "PP-OCRv4/en_PP-OCRv3_det_infer.onnx", "en_PP-OCRv3_det_infer.onnx",
     "f139598bc2af4e4b6fe98dec11574e30edfdd91fc94ac1425c18ace3bd5a866b"),
    (rapidocr + "PP-OCRv3/en_PP-OCRv3_rec_infer.onnx", "en_PP-OCRv3_rec_infer.onnx",
     "ef7abd8bd3629ae57ea2c28b425c1bd258a871b93fd2fe7c433946ade9b5d9ea"),
    (paddle_repo + "LICENSE", "en_PP-OCRv3.LICENSE",
     "3840c5c0c61c294264d2dd77b8777be6ddd90121ef4e0e64abcd22edea581d6e"),
    (ours + "orientation-v1/orientation-v1.onnx", "orientation-v1.onnx",
     "89991849c486286ae058c116bd169419bbca7acca78d997e7f71d1ba2bffc5af"),
    (ours + "orientation-v2/orientation-v2.npz", "orientation-v2.npz",
     "175ecb6c792cec63cac45b767a8420619916bed477730d66fdb5b1137880f788"),
]
for url, name, sha in files:
    data = urllib.request.urlopen(url, timeout=300).read()
    assert hashlib.sha256(data).hexdigest() == sha, f"sha256 mismatch: {name}"
    open("/weights/" + name, "wb").write(data)
EOF

# the disc reader's binary (m35): the app runs its `index` on disc images; see docker/build-ripper.sh
FROM --platform=$BUILDPLATFORM rust:1.100.1-slim-trixie@sha256:bdf548b9314415469f081d13981d641e7720fb716ca288af2006993cdf8fd819 AS ripper
ARG TARGETARCH
ENV CARGO_TARGET_DIR=/target
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY apps/ripper apps/ripper
COPY docker/build-ripper.sh /
RUN --mount=type=cache,target=/usr/local/cargo/registry --mount=type=cache,target=/target,sharing=locked \
    /build-ripper.sh "$TARGETARCH"

# our own small ffmpeg (m37, LGPL, no network code): what it can do is in docker/build-ffmpeg.sh. The sha256 was
# checked against ffmpeg.org's signature (key FCF9 86EA 15E6 E293 A564 4F10 B432 2F04 D676 58D8, the one in Debian's
# ffmpeg package too); look at https://ffmpeg.org/security.html at each release. Each GitHub release of ours carries
# this source file (release.yml).
FROM --platform=$BUILDPLATFORM python:3.14-slim-trixie@sha256:38252129834048ebaf378a26f982717f92dc6328708291e8638eb3d9c5940e58 AS ffmpeg-source
ARG TARGETARCH
ENV FFMPEG_URL=https://ffmpeg.org/releases/ffmpeg-7.1.6.tar.xz
COPY docker/build-ffmpeg.sh /
RUN /build-ffmpeg.sh packages "$TARGETARCH"
ADD --checksum=sha256:d1406dea139dba8b99409d78222272fe25fe30cc5dad7e11c70874f45e4ed17f $FFMPEG_URL /ffmpeg.tar.xz
WORKDIR /src
RUN tar -xf /ffmpeg.tar.xz --strip-components=1

FROM ffmpeg-source AS ffmpeg
ARG TARGETARCH
RUN /build-ffmpeg.sh build "$TARGETARCH"

FROM python:3.14-slim-trixie@sha256:38252129834048ebaf378a26f982717f92dc6328708291e8638eb3d9c5940e58
# psmisc (killall) is for Epson Scan 2 (m12); libusb and libjbig come with sane-utils. Its files
# are never in the image: the links below point where the driver expects its files to /drivers,
# the volume the `drivers` service prepares from the user's uploads (read-only here). Without a
# prepared driver the links dangle and the backend is simply not loaded.
RUN apt-get update \
    && apt-get install -y --no-install-recommends sane-utils sane-airscan libimage-exiftool-perl \
        psmisc \
    && rm -rf /var/lib/apt/lists/* \
    && case "$(dpkg --print-architecture)" in amd64) ma=x86_64-linux-gnu;; arm64) ma=aarch64-linux-gnu;; esac \
    && ln -s /drivers/epsonscan2/lib "/usr/lib/$ma/epsonscan2" \
    && ln -s /drivers/epsonscan2/share /usr/share/epsonscan2 \
    && ln -s /drivers/epsonscan2/libexec /usr/libexec/epsonscan2-ocr \
    && ln -s ../epsonscan2/libsane-epsonscan2.so "/usr/lib/$ma/sane/libsane-epsonscan2.so.1" \
    && echo epsonscan2 > /etc/sane.d/dll.d/epsonscan2 \
    && useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin immascan \
    && mkdir /data /drivers && chown immascan:immascan /data /drivers
COPY --from=venv /app/.venv /app/.venv
COPY --from=web /web/out /app/web
COPY --from=weights /weights /app/weights
COPY --from=ripper /out /app/bin
COPY --from=ffmpeg /out /app/bin
# runs for each architecture: an LGPL build, and nothing but files and pipes
RUN /app/bin/ffmpeg -v error -L | grep -q "GNU Lesser General Public" \
    && ! /app/bin/ffmpeg -v error -buildconf | grep -E "enable-(gpl|version3|nonfree)" \
    && [ "$(/app/bin/ffmpeg -v error -protocols | grep '^  ' | sort -u | xargs)" = "file pipe" ] \
    && /app/bin/ffprobe -v error -version > /dev/null
COPY apps/api/src/immascan_api/weights/SOURCES.md /app/weights/SOURCES.md
# the host updater (deploy/immascan-update.sh) extracts this, so the compose file always matches the image
COPY deploy/compose.yaml /app/deploy/compose.yaml
COPY --chmod=755 docker/entrypoint.sh /app/entrypoint.sh
# low-memory mode reads the face embedder from this copy: 7 MB instead of 60
RUN ORT_DISABLE_TELEMETRY=1 /app/.venv/bin/python -c "from pathlib import Path; from immascan_api import faces; faces.split_sface(Path('/app/weights') / faces.SFACE_FILE)" \
    && ls /app/weights/*.split.onnx /app/weights/*.split.bin
# late, so a new version does not bust the apt and dependency layers
ARG IMMASCAN_VERSION=dev
LABEL org.opencontainers.image.version=$IMMASCAN_VERSION
# ONNX Runtime reports to Microsoft when a model is loaded, unless this is set
ENV ORT_DISABLE_TELEMETRY=1
ENV IMMASCAN_VERSION=$IMMASCAN_VERSION \
    PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    IMMASCAN_DATA=/data \
    IMMASCAN_WEB_DIR=/app/web \
    IMMASCAN_WEIGHTS_DIR=/app/weights \
    IMMASCAN_PORT=8470 \
    IMMASCAN_LOG_LEVEL=info \
    IMMASCAN_TRUSTED_PROXIES=
USER 10001
VOLUME /data
EXPOSE 8470
# no urllib: with it this takes 14 MB instead of 8, which a board with 512 MB may not have
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-ISc", "import os, socket, sys; s = socket.create_connection(('127.0.0.1', int(os.environ['IMMASCAN_PORT'])), 4); s.sendall(b'GET /api/health HTTP/1.0\\r\\nHost: 127.0.0.1\\r\\n\\r\\n'); sys.exit(b' 200 ' not in s.recv(64))"]
# low-memory mode sets its allocator and libvips variables, then runs the command
ENTRYPOINT ["/app/entrypoint.sh"]
# exec form would not expand the env; no trusted proxies by default, so X-Forwarded-* is ignored
CMD ["sh", "-c", "exec uvicorn immascan_api.main:app --host 0.0.0.0 --port \"$IMMASCAN_PORT\" --log-level \"$IMMASCAN_LOG_LEVEL\" --proxy-headers --forwarded-allow-ips \"$IMMASCAN_TRUSTED_PROXIES\""]
