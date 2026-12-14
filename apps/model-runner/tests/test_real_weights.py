"""Runs the real InsightFace weights when a user has downloaded them; skipped otherwise.
IMMASCAN_TEST_MODELS is a models dir laid out like the runner's /models volume."""

import io
import os
from pathlib import Path

import numpy as np
import pytest
from immascan_model_runner.main import Runner
from immascan_model_runner.registry import REGISTRY
from PIL import Image

ENTRY = REGISTRY["insightface-buffalo_l"]
DIR = Path(os.environ.get("IMMASCAN_TEST_MODELS", "/nonexistent"))

pytestmark = [
    pytest.mark.models,
    pytest.mark.skipif(
        not (DIR / ENTRY.id / "model.onnx").is_file(), reason="weights not downloaded"
    ),
]


def test_real_buffalo_l_embeds_a_crop() -> None:
    runner = Runner(ENTRY, DIR, env_accepted=False)
    runner.prepare()  # verifies the sha256, then loads
    assert runner.ready
    rng = np.random.default_rng(0)
    buf = io.BytesIO()
    Image.fromarray(rng.integers(0, 256, (112, 112, 3), dtype=np.uint8)).save(buf, "PNG")
    model_id, out = runner.infer(buf.getvalue())
    vec = np.asarray(out)
    assert model_id == ENTRY.id
    assert vec.shape == (ENTRY.dim,) and np.isfinite(vec).all() and np.linalg.norm(vec) > 0
