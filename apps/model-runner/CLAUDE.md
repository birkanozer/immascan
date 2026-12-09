# apps/model-runner

Separate FastAPI service (package `immascan_model_runner`, uv workspace member) that will host one model per container so licences stay separated. m0 ships only the skeleton: `GET /health` and `GET /info` (`ready: false`).

## Commands (repo root)

- Run: `uv run uvicorn immascan_model_runner.main:app --port 8471`.
- Test: `uv run pytest apps/model-runner/tests -q`.
- Image: `docker buildx bake model-runner` (`docker/Dockerfile.model-runner`, port 8471, no weights inside).

## Conventions

- Depends on FastAPI and uvicorn only; never import `immascan_api`. The core talks to runners over HTTP on the compose network.
- The model is chosen by `IMMASCAN_MODEL`; weights live in the `/models` volume and are downloaded by the user, after the runner shows the licence and `IMMASCAN_ACCEPT_LICENCE=true` is set.
- Keep ML dependencies out of the root dev group; add them to this package only.
