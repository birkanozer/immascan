"""What the images promise in the README."""

from pathlib import Path

import pytest

DOCKER = Path(__file__).parents[2] / "docker"


@pytest.mark.parametrize("name", ["Dockerfile", "Dockerfile.model-runner"])
def test_onnx_runtime_does_not_call_home(name: str) -> None:
    final = (DOCKER / name).read_text().rsplit("\nFROM ", 1)[1]  # what runs, not a build stage
    assert "\nENV ORT_DISABLE_TELEMETRY=1\n" in final
