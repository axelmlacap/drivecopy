import json
from pathlib import Path

import pytest
from fake_drive import FakeDrive, doc, file, folder, form
from typer.testing import CliRunner

from drivecopy import cli
from drivecopy.config import save_disk
from drivecopy.disk import Disk
from drivecopy.errors import DiskError
from drivecopy.names import suffixed

F1, F2 = suffixed("Fotos", "f1", True), suffixed("Fotos", "f2", True)
ANA = [
    folder("Fotos", "f1", file("a", "1", "uno"), owner="ana@x"),
    folder("Fotos", "f2", file("a", "2", "dos"), owner="luis@x"),
]


class App:
    def __init__(self, home: Path, monkeypatch) -> None:
        self.home = home
        self.mount = home / "KINGSTON"
        self.mount.mkdir()
        self.backup = self.mount / "Drive"
        self.drive = FakeDrive()
        self.interactive = False
        self.free = 10**12
        self.config = home / ".config/drivecopy/config.toml"
        self.logs = home / ".local/state/drivecopy/logs"
        save_disk(self.config, "U-1")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setattr(cli, "_open_drive", lambda: self.drive)
        monkeypatch.setattr(cli, "find_disk", self.find_disk)
        monkeypatch.setattr(cli, "free_and_cluster", lambda _: (self.free, 1))
        monkeypatch.setattr(cli, "_interactive", lambda: self.interactive)
        monkeypatch.setattr(cli.time, "sleep", lambda _: None)

    def find_disk(self, uuid: str) -> Disk:
        assert uuid == "U-1"
        return Disk(uuid, "KINGSTON", "exfat", self.mount)

    def __call__(self, *args: str, keys: str = ""):
        return CliRunner().invoke(cli.app, list(args), input=keys)

    def files(self) -> set[str]:
        return {
            str(path.relative_to(self.backup)) for path in self.backup.rglob("*") if path.is_file()
        }


@pytest.fixture
def app(tmp_path, monkeypatch) -> App:
    return App(tmp_path, monkeypatch)


def test_download_one_folder(app):
    app.drive = FakeDrive([folder("A", "a", folder("B", "b", file("x", "1"))), file("y", "2")])
    result = app("download", "A/B")
    assert result.exit_code == 0, result.output
    assert app.files() == {"Mi unidad/A/B/x"}
    assert "1 archivo bajado" in result.output


def test_download_everything_from_both_origins(app):
    app.drive = FakeDrive([file("x", "1")], [file("y", "2")])
    assert app("download", "--all").exit_code == 0
    assert app.files() == {"Mi unidad/x"}
    assert app("download", "--shared", "--all").exit_code == 0
    assert app.files() == {"Mi unidad/x", "Compartido conmigo/y"}


def test_download_profile(app):
    app.config.write_text(
        app.config.read_text() + '\n[profiles.v]\nmy_drive = ["A"]\nshared = "all"\n'
    )
    app.drive = FakeDrive([folder("A", "a", file("x", "1")), file("z", "3")], [file("y", "2")])
    assert app("download", "--profile", "v").exit_code == 0
    assert app.files() == {"Mi unidad/A/x", "Compartido conmigo/y"}


def test_unknown_profile(app):
    result = app("download", "--profile", "nada")
    assert result.exit_code == 1
    assert "nada" in result.output


@pytest.mark.parametrize("command", ["download", "verify"])
def test_without_selection_explains_options(app, command):
    result = app(command)
    assert result.exit_code == 2
    assert "--all" in result.output


@pytest.mark.parametrize(
    "args",
    [
        ("A", "--all"),
        ("A", "--profile", "p"),
        ("--all", "--profile", "p"),
        ("--shared", "--profile", "p"),
        ("--all", "--id", "x"),
        ("A", "B", "--id", "x"),
    ],
)
def test_selection_modes_are_exclusive(app, args):
    assert app("download", *args).exit_code == 2


def test_dry_run_writes_nothing(app):
    app.drive = FakeDrive([file("x", "1", "hola"), form("Encuesta", "2")])
    result = app("download", "--all", "--dry-run")
    assert result.exit_code == 0
    assert "Mi unidad/x" in result.output
    assert "Encuesta" in result.output
    assert not app.backup.exists()
    assert not app.logs.exists()


def test_not_enough_space_stops_before_copying(app):
    app.drive = FakeDrive([file("x", "1", "hola" * 1000)])
    app.free = 1000
    result = app("download", "--all")
    assert result.exit_code == 1
    assert "No entra" in result.output
    assert not app.backup.exists()


def test_space_check_ignores_what_is_already_there(app):
    app.drive = FakeDrive([file("x", "1", "hola" * 1000)])
    app("download", "--all")
    app.free = 0
    assert app("download", "--all").exit_code == 0


def test_ambiguous_prompt_defaults_to_all(app):
    app.drive, app.interactive = FakeDrive(shared=ANA), True
    result = app("download", "--shared", "Fotos", keys="\n")
    assert result.exit_code == 0, result.output
    assert app.files() == {f"Compartido conmigo/{F1}/a", f"Compartido conmigo/{F2}/a"}
    assert "ana@x" in result.output
    assert "f2" in result.output


def test_ambiguous_prompt_picks_one(app):
    app.drive, app.interactive = FakeDrive(shared=ANA), True
    result = app("download", "--shared", "Fotos", keys="9\n2\n")
    assert result.exit_code == 0, result.output
    assert app.files() == {f"Compartido conmigo/{F2}/a"}


def test_non_interactive_downloads_all_and_says_so(app):
    app.drive = FakeDrive(shared=ANA)
    result = app("download", "--shared", "Fotos")
    assert result.exit_code == 0
    assert len(app.files()) == 2
    assert "coincide con 2 carpetas" in result.output


def test_id_skips_the_prompt(app):
    app.drive, app.interactive = FakeDrive(shared=ANA), True
    assert app("download", "--shared", "Fotos", "--id", "f1").exit_code == 0
    assert app.files() == {f"Compartido conmigo/{F1}/a"}


def test_wrong_id_downloads_nothing(app):
    app.drive = FakeDrive([folder("A", "a", file("x", "1"))])
    result = app("download", "A", "--id", "otro")
    assert result.exit_code == 1
    assert "otro" in result.output
    assert app.files() == set()


def test_exit_code_3_when_google_blocks_a_file(app):
    app.drive = FakeDrive([file("x", "1"), file("y", "2")])
    app.drive.errors = {"1": ["Error 403: cannotDownloadFile"] * 9}
    result = app("download", "--all")
    assert result.exit_code == 3
    assert "Mi unidad/x" in result.output


def test_exit_code_1_when_a_file_fails(app):
    app.drive = FakeDrive([file("x", "1"), form("f", "2")])
    app.drive.errors = {"1": ["connection reset"] * 9}
    result = app("download", "--all")
    assert result.exit_code == 1
    assert "connection reset" in result.output
    assert "repetí el mismo comando" in result.output


def test_waiting_to_retry_is_announced(app):
    app.drive = FakeDrive([file("x", "1")])
    app.drive.errors = {"1": ["connection reset"]}
    result = app("download", "--all")
    assert result.exit_code == 0
    assert "30 s" in result.output


def test_renamed_items_are_listed(app):
    app.drive = FakeDrive([file("n", "1"), file("N", "2")])
    result = app("download", "--all")
    assert suffixed("n", "1", False) in result.output


def test_log_records_the_outcome(app):
    app.drive = FakeDrive([file("x", "1"), form("f", "2")])
    app("download", "--all")
    [log] = app.logs.iterdir()
    records = [json.loads(line) for line in log.read_text().splitlines()]
    assert records[0]["targets"] == ["Mi unidad"]
    assert records[-1]["downloaded"] == 1
    assert records[-1]["skipped"][0]["path"] == "Mi unidad/f"


def test_empty_folder_is_success(app):
    app.drive = FakeDrive([folder("A", "a")])
    result = app("download", "A")
    assert result.exit_code == 0
    assert "0 archivos" in result.output


def test_verify_a_good_copy(app):
    app.drive = FakeDrive([file("x", "1"), doc("Nota", "2")])
    app("download", "--all")
    result = app("verify", "--all")
    assert result.exit_code == 0, result.output
    assert "solo que exista" in result.output


def test_verify_finds_corruption_and_missing(app):
    app.drive = FakeDrive([file("x", "1", "hola"), file("y", "2")])
    app("download", "--all")
    (app.backup / "Mi unidad/x").write_text("holb")
    (app.backup / "Mi unidad/y").unlink()
    result = app("verify", "--all")
    assert result.exit_code == 1
    assert "Mi unidad/x" in result.output
    assert "Mi unidad/y" in result.output


def test_verify_lists_blocked_separately(app):
    app.drive = FakeDrive([file("x", "1"), file("y", "2"), form("Encuesta", "3")])
    app.drive.errors = {"1": ["Error 403: cannotDownloadFile"]}
    app("download", "--all")
    result = app("verify", "--all")
    assert result.exit_code == 3, result.output
    assert "deshabilitó la descarga" in result.output
    assert "Encuesta" in result.output

    assert app("download", "--all").exit_code == 3
    (app.backup / "Mi unidad/x").unlink()
    assert app("verify", "--all").exit_code == 1, "it is no longer blocked, so it is missing"


def test_ls_shows_owner_and_id_only_for_duplicates(app):
    app.drive = FakeDrive(shared=[*ANA, folder("Obra", "o", owner="eva@x"), file("p.pdf", "9")])
    result = app("ls", "--shared")
    assert result.exit_code == 0
    assert "ana@x" in result.output
    assert "luis@x" in result.output
    assert "eva@x" not in result.output
    assert "Obra/" in result.output
    assert "p.pdf" in result.output


def test_ls_a_folder(app):
    app.drive = FakeDrive([folder("A", "a", folder("B", "b")), folder("C", "c")])
    result = app("ls", "A")
    assert "B/" in result.output
    assert "C/" not in result.output


def test_ctrl_c_prints_summary(app):
    app.drive = FakeDrive([file("x", "1"), file("y", "2"), file("Y", "3")])
    calls = []

    def interrupt():
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt

    app.drive.on_copy = interrupt
    result = app("download", "--all")
    assert result.exit_code == 130
    assert "1 de 3" in result.output
    assert "mismo comando" in result.output


def test_disk_unplugged_while_copying(app, monkeypatch):
    app.drive = FakeDrive([file("x", "1"), file("y", "2"), file("Y", "3")])

    def unplug():
        def gone(uuid):
            raise DiskError("El disco U-1 no está conectado.")

        monkeypatch.setattr(cli, "find_disk", gone)

    app.drive.on_copy = unplug
    result = app("download", "--all")
    assert result.exit_code == 1
    assert "no está conectado" in result.output
    assert "mismo comando" in result.output


def test_errors_have_no_traceback(app):
    result = app("download", "nada")
    assert result.exit_code == 1
    assert "No encontré" in result.output
    assert "Traceback" not in result.output
