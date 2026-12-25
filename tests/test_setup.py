import hashlib
import io
import stat
import zipfile
from pathlib import Path

import pytest
from fake_drive import FakeDrive, folder
from typer.testing import CliRunner

from drivecopy import cli, setup
from drivecopy.config import load_config
from drivecopy.disk import Disk
from drivecopy.errors import DrivecopyError
from drivecopy.setup import (
    authorize,
    ensure_rclone,
    install_rclone,
    read_credentials,
    write_rclone_config,
)

CLIENT_ID = "123-abc.apps.googleusercontent.com"
SECRET = "GOCSPX-secreto"


def fake_rclone(path: Path, body: str = "echo rclone v1.76.1") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return path


def package() -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("rclone-v1.76.1-linux-amd64/README.txt", "x")
        archive.writestr("rclone-v1.76.1-linux-amd64/rclone", "#!/bin/sh\necho rclone v1.76.1\n")
    return data.getvalue()


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    return tmp_path


def test_wrong_checksum_installs_nothing(tmp_path):
    dest = tmp_path / "bin" / "rclone"
    with pytest.raises(DrivecopyError, match="SHA-256"):
        install_rclone(package(), dest)
    assert not dest.exists()


def test_install(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "RCLONE_SHA256", hashlib.sha256(package()).hexdigest())
    dest = tmp_path / "bin" / "rclone"
    install_rclone(package(), dest)
    assert dest.stat().st_mode & 0o777 == 0o755
    assert [path.name for path in dest.parent.iterdir()] == ["rclone"]


def test_ensure_rclone_uses_a_recent_one(home):
    installed = fake_rclone(home / ".local/bin/rclone")
    assert ensure_rclone(lambda _: pytest.fail("asked")) == installed


@pytest.mark.parametrize("old", [True, False])
def test_ensure_rclone_installs_when_missing_or_old(home, monkeypatch, old):
    if old:
        fake_rclone(home / "bin/rclone", "echo rclone v1.60.1-DEV")
        monkeypatch.setenv("PATH", f"{home}/bin:/usr/bin:/bin")
    monkeypatch.setattr(setup, "RCLONE_SHA256", hashlib.sha256(package()).hexdigest())
    monkeypatch.setattr(setup, "_fetch", lambda _: package())
    assert ensure_rclone(lambda _: True) == home / ".local/bin/rclone"
    assert ensure_rclone(lambda _: pytest.fail("asked")) == home / ".local/bin/rclone"


def test_ensure_rclone_respects_a_no(home):
    with pytest.raises(DrivecopyError, match="rclone"):
        ensure_rclone(lambda _: False)
    assert not (home / ".local/bin/rclone").exists()


def test_config_is_private_and_read_only_scope(tmp_path):
    path = tmp_path / "conf" / "rclone.conf"
    write_rclone_config(path, CLIENT_ID, SECRET)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "scope = drive.readonly" in path.read_text()
    assert read_credentials(path) == (CLIENT_ID, SECRET)


def test_config_made_private_even_if_it_was_not(tmp_path):
    path = tmp_path / "rclone.conf"
    path.touch(0o644)
    write_rclone_config(path, CLIENT_ID, SECRET)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    ("client_id", "secret"), [("abc", SECRET), (SECRET, CLIENT_ID), (CLIENT_ID, "a b"), ("", "")]
)
def test_mistyped_credentials_are_rejected(tmp_path, client_id, secret):
    with pytest.raises(DrivecopyError):
        write_rclone_config(tmp_path / "rclone.conf", client_id, secret)
    assert not (tmp_path / "rclone.conf").exists()


def test_no_credentials_yet(tmp_path):
    assert read_credentials(tmp_path / "rclone.conf") is None


def test_secret_never_in_process_arguments(tmp_path):
    config = tmp_path / "rclone.conf"
    write_rclone_config(config, CLIENT_ID, SECRET)
    binary = fake_rclone(tmp_path / "rclone", f'echo "$@" > {tmp_path}/args')
    authorize(binary, config)
    args = (tmp_path / "args").read_text()
    assert "reconnect gdrive:" in args
    assert SECRET not in args


def test_failed_authorization(tmp_path):
    with pytest.raises(DrivecopyError, match="autoriz"):
        authorize(fake_rclone(tmp_path / "rclone", "exit 1"), tmp_path / "rclone.conf")


@pytest.fixture
def ready(home, monkeypatch) -> Path:
    """Everything `drivecopy setup` needs, except for the user's answers."""
    monkeypatch.setattr(cli, "ensure_rclone", lambda _: home / "rclone")
    monkeypatch.setattr(cli, "authorize", lambda *_: None)
    monkeypatch.setattr(cli, "_open_drive", lambda: FakeDrive([folder("A", "a")]))
    disks = [Disk("U-1", "UNO", "exfat", home / "UNO"), Disk("U-2", "DOS", "exfat", home / "DOS")]
    monkeypatch.setattr(cli, "external_disks", lambda: disks)
    return home / ".config/drivecopy"


def test_setup_command(ready):
    result = CliRunner().invoke(cli.app, ["setup"], input=f"{CLIENT_ID}\n{SECRET}\n2\n")
    assert result.exit_code == 0, result.output
    assert read_credentials(ready / "rclone.conf") == (CLIENT_ID, SECRET)
    assert load_config(ready / "config.toml").disk_uuid == "U-2"
    assert SECRET not in result.output


def test_rerun_can_keep_existing_credentials(ready):
    write_rclone_config(ready / "rclone.conf", CLIENT_ID, SECRET)
    result = CliRunner().invoke(cli.app, ["setup"], input="s\n1\n")
    assert result.exit_code == 0, result.output
    assert read_credentials(ready / "rclone.conf") == (CLIENT_ID, SECRET)


def test_setup_without_a_disk_keeps_the_authorization(ready, monkeypatch):
    monkeypatch.setattr(cli, "external_disks", list)
    result = CliRunner().invoke(cli.app, ["setup"], input=f"{CLIENT_ID}\n{SECRET}\n")
    assert result.exit_code == 1
    assert "disco" in result.output
    assert read_credentials(ready / "rclone.conf") == (CLIENT_ID, SECRET)


def test_download_identifies_itself(monkeypatch):
    """The rclone site answers 403 to Python's default user agent."""

    def urlopen(request, timeout):
        assert request.get_header("User-agent", "").startswith("drivecopy")
        return io.BytesIO(b"zip")

    monkeypatch.setattr(setup.urllib.request, "urlopen", urlopen)
    assert setup._fetch("https://example.com/x.zip") == b"zip"
