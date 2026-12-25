"""The only place that builds rclone commands and reads their output."""

import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from drivecopy.errors import AuthError, DrivecopyError

REMOTE = "gdrive"
MY_DRIVE_FS = f"{REMOTE}:"
SHARED_FS = f"{REMOTE},shared_with_me=true:"

MIN_VERSION = (1, 76, 0)
FATAL_EXIT_CODE = 7

# The characters rclone replaces on Windows. exFAT rejects the same ones.
_LOCAL_ENCODING = (
    "Slash,LtGt,DoubleQuote,Colon,Question,Asterisk,Pipe,BackSlash,Ctl,"
    "RightSpace,RightPeriod,InvalidUtf8,Dot"
)
_AUTH_FAILURE = re.compile(
    r"empty token found|invalid_grant|invalid_client|unauthorized_client|didn't find section"
    r"|there's no refresh token|deleted_client|authError|Error 401"
)
# rclone logs these, leaves items out of the listing, and still exits with 0.
_INCOMPLETE_LISTING = re.compile(r"Failed to get Drive exportFormats|search result INCOMPLETE")
_WATCH_SECONDS = 5
_EXIT_GRACE_SECONDS = 15


@dataclass(frozen=True)
class Entry:
    """A file or folder as listed by rclone. An unknown size is -1."""

    path: str
    name: str
    id: str
    is_dir: bool
    size: int
    mod_time: datetime
    mime: str = ""
    md5: str | None = None
    owner: str | None = None


@dataclass(frozen=True)
class CopyRun:
    """Outcome of one rclone copy.

    `errors` maps each failed path, relative to the source, to its last error. Errors that do
    not belong to a file are under the empty path.
    """

    exit_code: int
    errors: dict[str, str]


def folder_fs(drive_id: str) -> str:
    """Return the rclone source for a Drive folder, following shortcuts to their target."""
    return f"{REMOTE},root_folder_id={drive_id.partition('\t')[0]}:"


def find_rclone() -> Path | None:
    """Return the installed rclone, preferring this user's over the system's."""
    own = Path.home() / ".local/bin/rclone"
    if own.exists():
        return own
    found = shutil.which("rclone")
    return Path(found) if found else None


class Rclone:
    """Runs rclone with drivecopy's own configuration file."""

    def __init__(self, binary: Path, config: Path) -> None:
        self.binary = binary
        self.config = config

    def version(self) -> tuple[int, ...]:
        """Return the rclone version as numbers."""
        match = re.search(r"rclone v(\d+)\.(\d+)\.(\d+)", self._output(["version"]))
        if match is None:
            raise DrivecopyError(f"No pude leer la versión de {self.binary}.")
        return tuple(int(part) for part in match.groups())

    def ls(
        self,
        fs: str,
        *,
        recursive: bool = False,
        owners: bool = False,
        hashes: bool = False,
        all_docs: bool = False,
    ) -> list[Entry]:
        """List a source.

        With `all_docs`, Google documents that cannot be exported are included, and every
        Google document is listed without its export extension.
        """
        args = ["lsjson", fs, "--checkers", "16"]
        if recursive:
            args.append("--recursive")
        if owners:
            args.append("--metadata")
        if hashes:
            args += ["--hash", "--hash-type", "md5"]
        if all_docs:
            args.append("--drive-show-all-gdocs")
        return [_entry(item) for item in json.loads(self._output(args))]

    def ls_local(self, path: Path, *, hashes: bool = False) -> list[Entry]:
        """List a folder of the disk with the names its files have in Drive."""
        fs = _local_fs(path)
        # The encoded folder name is only known to rclone, so its exit code tells if it exists.
        probe = self._run(["lsjson", fs, "--max-depth", "1"])
        if probe.returncode == 3:
            return []
        return self.ls(fs, recursive=True, hashes=hashes)

    def copy_tree(
        self,
        src_fs: str,
        dst: Path,
        excludes: Sequence[str],
        log: Path,
        *,
        watch: Callable[[], None] = lambda: None,
    ) -> CopyRun:
        """Copy what is missing or changed from a source to a folder of the disk.

        `watch` is called every few seconds. If it raises, the copy is stopped.
        """
        with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8") as filters:
            filters.writelines(f"{pattern}\n" for pattern in excludes)
            filters.flush()
            args = ["copy", src_fs, _local_fs(dst), "--exclude-from", filters.name]
            args += ["--modify-window", "2s"]
            args += ["--transfers", "8", "--checkers", "16"]
            if sys.stdout.isatty():
                args.append("--progress")
            return self._copy(args, log, watch)

    def copy_id(
        self,
        drive_id: str,
        dst_file: Path,
        log: Path,
        *,
        watch: Callable[[], None] = lambda: None,
    ) -> CopyRun:
        """Copy one Drive file, given by ID, to an exact path of the disk."""
        target = drive_id.partition("\t")[0]
        args = ["backend", "copyid", MY_DRIVE_FS, target, _local_fs(dst_file)]
        return self._copy(args, log, watch)

    def _copy(self, args: list[str], log: Path, watch: Callable[[], None]) -> CopyRun:
        start = log.stat().st_size if log.exists() else 0
        # Retries are drivecopy's job: it knows which failures are worth repeating.
        args = [*args, "--retries", "1"]
        args += ["--use-json-log", "--log-level", "INFO", "--log-file", str(log)]
        exit_code = self._run_interactive(args, watch)
        errors = _read_errors(log, start)
        if any(_AUTH_FAILURE.search(message) for message in errors.values()):
            raise AuthError
        return CopyRun(exit_code, errors)

    def _command(self, args: list[str]) -> list[str]:
        return [str(self.binary), *args, "--config", str(self.config)]

    def _run(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(self._command(args), capture_output=True, text=True, check=False)

    def _output(self, args: list[str]) -> str:
        done = self._run(args)
        if _AUTH_FAILURE.search(done.stderr):
            raise AuthError
        if _INCOMPLETE_LISTING.search(done.stderr):
            raise DrivecopyError(
                "Google devolvió un listado incompleto. Probá de nuevo en un rato."
            )
        if done.returncode == 0:
            return done.stdout
        raise DrivecopyError(_explain(done.stderr))

    def _run_interactive(self, args: list[str], watch: Callable[[], None]) -> int:
        with subprocess.Popen(self._command(args)) as process:
            try:
                while True:
                    try:
                        return process.wait(_WATCH_SECONDS)
                    except subprocess.TimeoutExpired:
                        watch()
            except BaseException as error:
                # The terminal already sends Ctrl+C to rclone, which then cleans up.
                if not isinstance(error, KeyboardInterrupt):
                    process.terminate()
                try:
                    process.wait(_EXIT_GRACE_SECONDS)
                except subprocess.TimeoutExpired:
                    process.kill()
                raise


def _explain(stderr: str) -> str:
    """Return the last problem rclone reported, which can span several lines."""
    if "accessNotConfigured" in stderr:
        link = re.search(r"https://console\S+", stderr)
        where = link[0] if link else "https://console.cloud.google.com/"
        return (
            "La API de Google Drive no está habilitada en tu proyecto de Google Cloud. "
            f"Tenés que habilitarla en {where} y probar de nuevo en unos minutos."
        )
    lines = stderr.strip().splitlines()
    starts = [i for i, line in enumerate(lines) if re.search(r"CRITICAL|ERROR|NOTICE", line)]
    detail = "\n".join(lines[starts[-1] :] if starts else lines[-1:])
    return f"rclone falló: {detail or 'sin detalle'}"


def _local_fs(path: Path) -> str:
    return f":local,encoding='{_LOCAL_ENCODING}',case_insensitive=true:{path}"


def _entry(item: dict) -> Entry:
    return Entry(
        path=item["Path"],
        name=item["Name"],
        id=item.get("ID", ""),
        is_dir=item["IsDir"],
        size=item["Size"],
        mod_time=datetime.fromisoformat(item["ModTime"]),
        mime=item.get("MimeType", ""),
        md5=item.get("Hashes", {}).get("md5"),
        owner=item.get("Metadata", {}).get("owner"),
    )


def _read_errors(log: Path, start: int) -> dict[str, str]:
    errors: dict[str, str] = {}
    if not log.exists():
        return errors
    with log.open("rb") as file:
        file.seek(start)
        for line in file:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if record.get("level") in {"error", "critical", "fatal"}:
                errors[record.get("object", "")] = record.get("msg", "")
    return errors
