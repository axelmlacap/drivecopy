"""The whole download with the real rclone, from one local folder to another."""

import os
import subprocess
import time
from dataclasses import replace

from drivecopy.compare import compare
from drivecopy.planning import Target, build_plan
from drivecopy.rclone import Rclone, _local_fs
from drivecopy.transfer import download


class LocalSource(Rclone):
    """Gives local files the unique IDs that Drive files have."""

    def ls(self, fs, **options):
        return [replace(entry, id=entry.path) for entry in super().ls(fs, **options)]


def test_resumes_after_being_killed(rclone, tmp_path):
    src, root, log = tmp_path / "src", tmp_path / "Drive", tmp_path / "run.jsonl"
    (src / "a: b").mkdir(parents=True)
    (src / "a: b" / "¿chico?.txt").write_text("hola")
    (src / "grande.bin").write_bytes(os.urandom(3_000_000))
    command = [rclone.binary, "copy", src, _local_fs(root / "D"), "--bwlimit", "500k"]
    with subprocess.Popen([*command, "--config", rclone.config]) as process:
        deadline = time.monotonic() + 10
        while not list(root.rglob("*.partial")):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        process.kill()
    assert not (root / "D" / "grande.bin").exists()

    rclone = LocalSource(rclone.binary, rclone.config)
    plan = build_plan(rclone, [Target(str(src), "D")])
    result = download(rclone, plan, root, log, check_disk=lambda: None)

    assert result.failed == {}
    verified = compare(plan.files, rclone.ls_local(root, hashes=True), hashes=True)
    assert len(verified.ok) == 2
    assert download(rclone, plan, root, log, check_disk=lambda: None).downloaded == 0
