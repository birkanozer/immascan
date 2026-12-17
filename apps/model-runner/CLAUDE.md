# apps/model-runner

Separate FastAPI service (package `immascan_model_runner`, uv workspace member) that hosts one model per container so licences stay separated. `GET /health`, `GET /info` (licence name, upstream licence text, its permalink and sha256, state, threshold, `ready`), `GET /prove?nonce=` (HMAC of the nonce with its token), `POST /accept`, `POST /select` (switch to another pack under the same licence) and `POST /remove` (weights and acceptance record), all signed by the core, and, for an embedder, `POST /embed` (112 px PNG in, vector out). `registry.py` lists the models (weights URL, sha256, licence); `main.Runner` verifies or downloads them.

## Commands (repo root)

- Run: `uv run uvicorn immascan_model_runner.main:app --port 8471`.
- Test: `uv run pytest apps/model-runner/tests -q`.
- Image: `docker buildx bake model-runner` (`docker/Dockerfile.model-runner`, port 8471, no weights inside). The build deletes unused parts of the venv (onnxruntime tools, the ONNX Runtime C library, Pillow formats other than PNG, test suites): new code that needs one of them must take it off that list.

## Conventions

- Depends on FastAPI, uvicorn, onnxruntime, numpy and Pillow; never import `immascan_api`. The core talks to runners over HTTP on the compose network.
- The model (pack) is, in order: the one chosen in Settings (`/models/selected-model`), `IMMASCAN_MODEL`, then `registry.default_model(platform.machine())` (buffalo_s on ARM, buffalo_l elsewhere); weights live in the `/models` volume and are downloaded only after an acceptance is recorded there (`licence-accepted.json`, matching the sha256 of the licence text): from Settings > Models (`POST /accept`) or `IMMASCAN_ACCEPT_LICENCE=true`. A failed record means no download.
- The runner makes `/models/runner-token` once; the core mounts the volume read-only. The token never crosses the network: `/prove` and `/accept` use HMAC-SHA256 over purpose-prefixed messages (`prove:<nonce>`, `accept:<model>:<licence sha256>`, `select:<model>`, `remove:<model>`). No host port is published.
- Keep ML dependencies out of the root dev group; add them to this package only.
- A new model is one `registry.Entry` with a permissive or user-accepted licence, a pinned URL and sha256 read from the host's metadata. Tests use a fake entry and a fake downloader; real weights only in `tests/test_real_weights.py` (`-m models`, needs `IMMASCAN_TEST_MODELS`).
