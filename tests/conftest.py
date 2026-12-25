import shutil
from pathlib import Path

import pytest

from drivecopy.rclone import Rclone


@pytest.fixture
def rclone(tmp_path: Path) -> Rclone:
    """Return a wrapper around the real rclone, for local to local tests."""
    binary = shutil.which("rclone")
    if binary is None:
        pytest.skip("rclone is not installed")
    config = tmp_path / "rclone.conf"
    config.touch()
    return Rclone(Path(binary), config)
