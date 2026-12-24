"""What `docker compose up -d` starts without any setting."""

from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize("name", ["deploy/compose.yaml", "compose.yaml", "compose.dev.yaml"])
def test_the_disc_reader_is_on_by_default(name: str) -> None:
    text = (ROOT / name).read_text()
    service = text[text.index("\n  ripper:\n") :].split("\n\n")[0]
    assert "scale: ${IMMASCAN_DISC_READER:-1}" in service
    assert "profiles:" not in service
    assert "devices:" not in service  # it would stop the start on a machine without a drive
