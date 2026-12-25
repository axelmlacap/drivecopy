"""Runs a plan until everything that can be on disk is there."""

import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from drivecopy.compare import compare
from drivecopy.planning import FileJob, Plan, PlannedFile, Skipped, TreeJob
from drivecopy.rclone import FATAL_EXIT_CODE, CopyRun, Entry

RETRY_DELAYS = (30, 60, 120, 240)

# Google's reasons for refusing a download. Trying again does not help.
_BLOCKED = {
    "cannotDownloadFile": "su dueño deshabilitó la descarga",
    "cannotExportFile": "su dueño deshabilitó la descarga",
    "insufficientFilePermissions": "no tenés permiso para bajarlo",
    "cannotDownloadAbusiveFile": "Google lo marcó como malware o spam",
    "exportSizeLimitExceeded": "es demasiado grande para que Google lo exporte",
}
_BLOCKED_CODE = re.compile("|".join(_BLOCKED))


class Copier(Protocol):
    def ls_local(self, path: Path, *, hashes: bool = False) -> list[Entry]: ...

    def copy_tree(self, src_fs: str, dst: Path, excludes: Sequence[str], log: Path) -> CopyRun: ...

    def copy_id(self, drive_id: str, dst_file: Path, log: Path) -> CopyRun: ...


@dataclass(frozen=True)
class Result:
    downloaded: int
    already: int
    failed: dict[str, str]
    """Path and reason of each file that should be on disk and is not."""
    skipped: list[Skipped]
    """Items Google does not let anyone, or this account, download."""


class BlockedStore:
    """Remembers which files Google refused, so `verify` can tell them from lost ones."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, str]:
        """Return the reason for each blocked Drive ID."""
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def save(self, blocked: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(blocked, ensure_ascii=False, indent=2), encoding="utf-8")


def download(
    drive: Copier,
    plan: Plan,
    root: Path,
    log: Path,
    *,
    check_disk: Callable[[], None],
    sleep: Callable[[float], None] = time.sleep,
) -> Result:
    """Copy what is missing, and judge the outcome by what ends up on disk.

    `check_disk` has to raise when the disk is gone, so nothing is written in its place.
    """
    check_disk()
    files = plan.files
    pending = compare(files, drive.ls_local(root)).pending
    already = len(files) - len(pending)
    reasons: dict[str, str] = {}
    blocked: dict[str, str] = {}

    for delay in (*RETRY_DELAYS, None):
        if not pending:
            break
        reasons, fatal = _attempt(drive, plan, pending, root, log, check_disk)
        pending = compare(files, drive.ls_local(root)).pending
        blocked = {
            file.path: _BLOCKED[match[0]]
            for file in pending
            if (match := _BLOCKED_CODE.search(reasons.get(file.path, "")))
        }
        if fatal or delay is None or len(blocked) == len(pending):
            break
        sleep(delay)

    unknown = reasons.get("", "rclone no informó el motivo")
    return Result(
        downloaded=len(files) - already - len(pending),
        already=already,
        failed={
            file.path: reasons.get(file.path, unknown)
            for file in pending
            if file.path not in blocked
        },
        skipped=plan.skipped
        + [
            Skipped(file.path, file.id, blocked[file.path])
            for file in pending
            if file.path in blocked
        ],
    )


def _attempt(
    drive: Copier,
    plan: Plan,
    pending: Sequence[PlannedFile],
    root: Path,
    log: Path,
    check_disk: Callable[[], None],
) -> tuple[dict[str, str], bool]:
    """Run every job with pending files. Return the errors by path, and if one was fatal."""
    wanted = {file.path for file in pending}
    errors: dict[str, str] = {}
    fatal = False
    for job in (*plan.trees, *plan.singles):
        if not wanted.intersection(file.path for file in _files(job)):
            continue
        check_disk()
        run = _run(drive, job, root, log)
        for path, message in run.errors.items():
            errors[_error_path(job, path)] = message
        if run.exit_code == FATAL_EXIT_CODE:
            fatal = True
            break
    check_disk()
    return errors, fatal


def _files(job: TreeJob | FileJob) -> tuple[PlannedFile, ...]:
    return job.files if isinstance(job, TreeJob) else (job.file,)


def _run(drive: Copier, job: TreeJob | FileJob, root: Path, log: Path) -> CopyRun:
    if isinstance(job, TreeJob):
        return drive.copy_tree(job.fs, root / job.dest, job.excludes, log)
    return drive.copy_id(job.file.id, root / job.file.path, log)


def _error_path(job: TreeJob | FileJob, path: str) -> str:
    if isinstance(job, FileJob):
        return job.file.path
    return f"{job.dest}/{path}" if path else ""
