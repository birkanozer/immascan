# apps/model-runner

Separate FastAPI service (package `immascan_model_runner`, uv workspace member) that hosts one model per container so licences stay separated. `GET /health`, `GET /info` (licence, state, threshold, `ready`) and, for an embedder, `POST /embed` (112 px PNG in, vector out). `registry.py` lists the models (weights URL, sha256, licence); `main.Runner` verifies or downloads them.

## Commands (repo root)

- Run: `uv run uvicorn immascan_model_runner.main:app --port 8471`.
- Test: `uv run pytest apps/model-runner/tests -q`.
- Image: `docker buildx bake model-runner` (`docker/Dockerfile.model-runner`, port 8471, no weights inside).

## Conventions

- Depends on FastAPI, uvicorn, onnxruntime, numpy and Pillow; never import `immascan_api`. The core talks to runners over HTTP on the compose network.
- The model is chosen by `IMMASCAN_MODEL`; weights live in the `/models` volume and are downloaded by the user, after the runner shows the licence and `IMMASCAN_ACCEPT_LICENCE=true` is set.
- Keep ML dependencies out of the root dev group; add them to this package only.
- A new model is one `registry.Entry` with a permissive or user-accepted licence, a pinned URL and sha256 read from the host's metadata. Tests use a fake entry and a fake downloader; real weights only in `tests/test_real_weights.py` (`-m models`, needs `IMMASCAN_TEST_MODELS`).
