import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data: Path
    workers: int
    max_upload_mb: int
    version: str
    web_dir: Path
    geonames_url: str
    export_root: Path
    drivers: Path  # prepared scanner drivers, read-only (the `drivers` volume)
    dispatch: str  # api: this process runs every job; worker: only scans, a worker the rest
    model_runner: str  # the compose runner, registered when it answers; empty: none
    model_runner_token: Path  # its token (its volume, read-only); sent to that URL only
    ripper_bin: Path  # lists the files in a disc image (m35)
    ffmpeg_dir: Path  # our own ffmpeg and ffprobe (m37), never the system's
    orientation: str | None  # v1 or v2 forces the classifier; None: Settings decides (m31)
    low_memory: bool | None  # IMMASCAN_LOW_MEMORY 1/0 forces low-memory mode; None: detected (m34)

    @classmethod
    def from_env(cls) -> Settings:
        env = os.environ.get

        def num(name: str, default: int) -> int:
            raw = env(name, str(default))
            try:
                return int(raw)
            except ValueError:
                raise ValueError(f"{name} must be an integer, got {raw!r}") from None

        dispatch = env("IMMASCAN_DISPATCH", "api")
        if dispatch not in ("api", "worker"):
            raise ValueError(f"IMMASCAN_DISPATCH must be api or worker, got {dispatch!r}")
        orientation = env("IMMASCAN_ORIENTATION") or None
        if orientation not in (None, "v1", "v2"):
            raise ValueError(f"IMMASCAN_ORIENTATION must be v1 or v2, got {orientation!r}")
        low_memory = env("IMMASCAN_LOW_MEMORY") or None
        if low_memory not in (None, "0", "1"):
            raise ValueError(f"IMMASCAN_LOW_MEMORY must be 0 or 1, got {low_memory!r}")
        return cls(
            data=Path(env("IMMASCAN_DATA", "/data")),
            workers=num("IMMASCAN_WORKERS", 1),
            max_upload_mb=num("IMMASCAN_MAX_UPLOAD_MB", 500),
            web_dir=Path(env("IMMASCAN_WEB_DIR", "/app/web")),
            export_root=Path(env("IMMASCAN_EXPORT_ROOT", "/export")),
            drivers=Path(env("IMMASCAN_DRIVERS", "/drivers")),
            version=env("IMMASCAN_VERSION", "dev"),
            dispatch=dispatch,
            model_runner=env("IMMASCAN_MODEL_RUNNER", "http://model-insightface:8471"),
            model_runner_token=Path(
                env("IMMASCAN_MODEL_RUNNER_TOKEN", "/model-runner/runner-token")
            ),
            geonames_url=env("IMMASCAN_GEONAMES_URL", "https://download.geonames.org/export/dump"),
            ripper_bin=Path(env("IMMASCAN_RIPPER_BIN", "/app/bin/immascan-ripper")),
            ffmpeg_dir=Path(env("IMMASCAN_FFMPEG_DIR", "/app/bin")),
            orientation=orientation,
            low_memory=None if low_memory is None else low_memory == "1",
        )
