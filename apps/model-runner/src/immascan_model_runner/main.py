import os

from fastapi import FastAPI


def create_app() -> FastAPI:
    app = FastAPI(title="ImmaScan model runner")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/info")
    def info() -> dict[str, str | bool | None]:
        # shortcut: kind/licence stay null, ready stays false until the model registry exists (m4+)
        return {
            "id": os.environ.get("IMMASCAN_MODEL"),
            "ready": False,
            "kind": None,
            "licence": None,
        }

    return app


app = create_app()
