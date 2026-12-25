import time
from pathlib import Path

import pytest

from drivecopy.errors import AuthError, DiskError, DrivecopyError
from drivecopy.names import glob_escape
from drivecopy.rclone import Rclone, folder_fs


@pytest.fixture
def src(tmp_path: Path) -> Path:
    path = tmp_path / "src"
    path.mkdir()
    return path


@pytest.fixture
def dst(tmp_path: Path) -> Path:
    return tmp_path / "dst"


@pytest.fixture
def log(tmp_path: Path) -> Path:
    return tmp_path / "run.jsonl"


def script(tmp_path: Path, body: str) -> Rclone:
    binary = tmp_path / "fake-rclone"
    binary.write_text(f"#!/bin/sh\n{body}\n")
    binary.chmod(0o755)
    return Rclone(binary, tmp_path / "rclone.conf")


def test_version(rclone):
    assert rclone.version() >= (1, 76, 0)


def test_copy_encodes_names_exfat_rejects(rclone, src, dst, log):
    (src / "x: y").mkdir()
    (src / "x: y" / '¿que? "si".txt').write_text("hi")

    assert rclone.copy_tree(str(src), dst / "D: 1", [], log).exit_code == 0

    assert (dst / "D： 1" / "x： y" / "¿que？ ＂si＂.txt").read_text() == "hi"
    paths = [entry.path for entry in rclone.ls_local(dst)]
    assert 'D: 1/x: y/¿que? "si".txt' in paths


def test_list_reads_size_time_and_hash(rclone, src):
    (src / "a.txt").write_text("hola")
    [entry] = rclone.ls(str(src), recursive=True, hashes=True)
    assert (entry.path, entry.name, entry.size, entry.is_dir) == ("a.txt", "a.txt", 4, False)
    assert entry.md5 == "4d186321c1a7f0f354b297e8914ab240"
    assert abs(entry.mod_time.timestamp() - (src / "a.txt").stat().st_mtime) < 0.001


def test_missing_local_folder_is_empty(rclone, tmp_path):
    assert rclone.ls_local(tmp_path / "nope") == []


def test_copy_resumes_only_missing_files(rclone, src, dst, log):
    (src / "a.txt").write_text("a")
    rclone.copy_tree(str(src), dst, [], log)
    inode = (dst / "a.txt").stat().st_ino
    (src / "b.txt").write_text("b")

    rclone.copy_tree(str(src), dst, [], log)

    assert (dst / "a.txt").stat().st_ino == inode
    assert (dst / "b.txt").read_text() == "b"


def test_copy_reports_only_errors_of_this_run(rclone, src, dst, log):
    (src / "big.bin").write_text("x")
    (src / "big.bin").chmod(0)
    failed = rclone.copy_tree(str(src), dst, [], log)
    assert failed.exit_code != 0
    assert "permission denied" in failed.errors["big.bin"]

    (src / "big.bin").chmod(0o644)
    retried = rclone.copy_tree(str(src), dst, [], log)
    assert (retried.exit_code, retried.errors) == (0, {})


def test_excludes_are_literal(rclone, src, dst, log):
    names = ["b[1]{x}*.txt", "b1x.txt", "trailing ", "trailing", "two\nlines"]
    for name in names:
        (src / name).write_text("x")
    excluded = ["b[1]{x}*.txt", "trailing ", "two\nlines"]

    rclone.copy_tree(str(src), dst, [f"/{glob_escape(name)}" for name in excluded], log)

    assert {path.name for path in dst.iterdir()} == {"b1x.txt", "trailing"}


def test_failed_listing_raises(rclone, tmp_path):
    with pytest.raises(DrivecopyError):
        rclone.ls(str(tmp_path / "nope"))


def test_partial_listing_is_never_used(tmp_path):
    broken = script(tmp_path, """echo '[{"Path":"a","Name":"a","Size":1}]'; exit 1""")
    with pytest.raises(DrivecopyError):
        broken.ls("gdrive:")


def test_missing_token_asks_for_setup(rclone):
    rclone.config.write_text("[gdrive]\ntype = drive\nclient_id = x\nclient_secret = y\n")
    with pytest.raises(AuthError, match="drivecopy setup"):
        rclone.ls("gdrive:")


def test_missing_remote_asks_for_setup(rclone):
    with pytest.raises(AuthError, match="drivecopy setup"):
        rclone.ls("gdrive:")


def test_expired_token_asks_for_setup(tmp_path):
    expired = script(
        tmp_path,
        """echo 'couldn'"'"'t fetch token: invalid_grant: Token has been expired' >&2; exit 1""",
    )
    with pytest.raises(AuthError, match="drivecopy setup"):
        expired.ls("gdrive:")


@pytest.mark.parametrize(
    "message",
    [
        "googleapi: Error 401: Request had invalid authentication credentials., authError",
        "couldn't fetch token: deleted_client: The OAuth client was deleted.",
    ],
)
def test_revoked_access_asks_for_setup(tmp_path, message):
    (tmp_path / "message").write_text(message)
    revoked = script(tmp_path, f"cat {tmp_path}/message >&2; exit 1")
    with pytest.raises(AuthError, match="drivecopy setup"):
        revoked.ls("gdrive:")


def test_disabled_api_says_how_to_enable_it(tmp_path):
    (tmp_path / "message").write_text(
        "2026/12/25 16:00:00 CRITICAL: Failed to lsjson: googleapi: Error 403: "
        "Google Drive API has not been used in project 12 before or it is disabled. "
        "Enable it by visiting "
        "https://console.developers.google.com/apis/api/drive.googleapis.com/overview?project=12 "
        "then retry.\nDetails:\n[\n  {}\n]\n, accessNotConfigured\n"
    )
    disabled = script(tmp_path, f"cat {tmp_path}/message >&2; exit 1")
    with pytest.raises(DrivecopyError, match=r"habilit.*overview\?project=12"):
        disabled.ls("gdrive:")


def test_error_of_several_lines_keeps_the_explanation(tmp_path):
    (tmp_path / "message").write_text(
        "2026/12/25 NOTICE: otra cosa\n2026/12/25 CRITICAL: lo importante\nDetails:\n[]\n"
    )
    broken = script(tmp_path, f"cat {tmp_path}/message >&2; exit 1")
    with pytest.raises(DrivecopyError, match="lo importante") as raised:
        broken.ls("gdrive:")
    assert "otra cosa" not in str(raised.value)


@pytest.mark.parametrize(
    "message",
    [
        "ERROR : Google drive root '': Failed to get Drive exportFormats and importFormats: x",
        "ERROR : Google drive root '': search result INCOMPLETE",
    ],
)
def test_incomplete_listing_is_an_error_even_if_rclone_succeeds(tmp_path, message):
    (tmp_path / "message").write_text(message)
    partial = script(tmp_path, f"cat {tmp_path}/message >&2; echo '[]'")
    with pytest.raises(DrivecopyError, match="incompleto"):
        partial.ls("gdrive:")


def test_copy_stops_when_the_disk_is_gone(tmp_path, log, monkeypatch):
    monkeypatch.setattr("drivecopy.rclone._WATCH_SECONDS", 0.05)
    endless = script(tmp_path, "exec sleep 30")

    def watch():
        raise DiskError("se desconectó")

    started = time.monotonic()
    with pytest.raises(DiskError):
        endless.copy_tree("gdrive:", tmp_path / "dst", [], log, watch=watch)
    assert time.monotonic() - started < 5


def test_one_file_over_quota_does_not_stop_the_rest(tmp_path, log):
    recorder = script(tmp_path, f'echo "$@" > {tmp_path}/args')
    recorder.copy_tree("gdrive:", tmp_path / "dst", [], log)
    assert "stop-on-download-limit" not in (tmp_path / "args").read_text()


def test_token_expiring_while_copying_asks_for_setup(tmp_path, log):
    expired = script(
        tmp_path,
        """while [ "$1" != --log-file ]; do shift; done
echo '{"level":"error","msg":"couldn'"'"'t fetch token: invalid_grant"}' >> "$2"; exit 1""",
    )
    with pytest.raises(AuthError, match="drivecopy setup"):
        expired.copy_tree("gdrive:", tmp_path / "dst", [], log)


def test_folder_shortcut_opens_its_target():
    assert folder_fs("target\tshortcut") == folder_fs("target")
    assert "target" in folder_fs("target")
