from datetime import timedelta
from pathlib import Path

import pytest
from fake_drive import WHEN, FakeDrive, doc, file, folder, form

from drivecopy.errors import DiskError
from drivecopy.names import suffixed
from drivecopy.planning import Target, build_plan
from drivecopy.rclone import MY_DRIVE_FS
from drivecopy.transfer import BlockedStore, download


class Run:
    """Downloads a fake Drive to a temporary folder."""

    def __init__(self, root: Path) -> None:
        self.root = root / "Drive"
        self.log = root / "run.jsonl"
        self.waits: list[float] = []
        self.check_disk = lambda: None

    def __call__(self, drive: FakeDrive):
        plan = build_plan(drive, [Target(MY_DRIVE_FS, "D")])
        return download(
            drive, plan, self.root, self.log, check_disk=self.check_disk, sleep=self.waits.append
        )

    def read(self, path: str) -> str:
        return (self.root / "D" / path).read_text()


@pytest.fixture
def run(tmp_path: Path) -> Run:
    return Run(tmp_path)


def test_everything_ends_on_disk_including_duplicates(run):
    drive = FakeDrive(
        [
            folder("Fotos", "f1", file("a", "1", "uno")),
            folder("Fotos", "f2", file("a", "2", "dos")),
            file("n.txt", "3", "tres"),
            file("N.txt", "4", "cuatro"),
            doc("Nota", "5"),
        ]
    )
    result = run(drive)
    assert (result.downloaded, result.already, result.failed, result.skipped) == (5, 0, {}, [])
    assert run.read(f"{suffixed('Fotos', 'f1', True)}/a") == "uno"
    assert run.read(f"{suffixed('Fotos', 'f2', True)}/a") == "dos"
    assert run.read(suffixed("n.txt", "3", False)) == "tres"
    assert run.read(suffixed("N.txt", "4", False)) == "cuatro"
    assert run.waits == []


def test_second_run_copies_nothing(run):
    drive = FakeDrive([file("a", "1"), file("b", "2"), file("B", "3")])
    run(drive)
    drive.copies.clear()
    result = run(drive)
    assert (result.downloaded, result.already, drive.copies) == (0, 3, [])


def test_modified_file_is_replaced_and_deleted_file_is_kept(run):
    changed = file("a", "1", "viejo")
    drive = FakeDrive([changed, file("b", "2", "borrado")])
    run(drive)
    drive.my_drive.children.pop()
    changed.content, changed.mod_time = b"nuevo", WHEN + timedelta(days=1)
    run(drive)
    assert (run.read("a"), run.read("b")) == ("nuevo", "borrado")


def test_retries_transient_errors_with_growing_delay(run):
    drive = FakeDrive([folder("A", "a", file("x", "1")), file("y", "2"), file("Y", "3")])
    drive.errors = {"1": ["connection reset"] * 2, "3": ["connection reset"]}
    result = run(drive)
    assert run.waits == [30, 60]
    assert (result.downloaded, result.failed) == (3, {})


def test_gives_up_and_reports_the_reason(run):
    drive = FakeDrive([folder("A", "a", file("x", "1")), file("y", "2")])
    drive.errors = {"1": ["connection reset"] * 99}
    result = run(drive)
    assert run.waits == [30, 60, 120, 240]
    assert result.failed == {"D/A/x": "connection reset"}
    assert result.downloaded == 1


def test_blocked_files_are_not_retried(run):
    drive = FakeDrive([file("a", "1"), doc("grande", "2"), file("z", "3"), file("Z", "4")])
    drive.errors = {
        "1": ["googleapi: Error 403: This file cannot be downloaded, cannotDownloadFile"] * 9,
        "2": ["googleapi: Error 403: too large, exportSizeLimitExceeded"] * 9,
        "4": ["googleapi: Error 403: abuse, cannotDownloadAbusiveFile"] * 9,
    }
    result = run(drive)
    assert (run.waits, result.failed, result.downloaded) == ([], {}, 1)
    reasons = {skipped.id: skipped.reason for skipped in result.skipped}
    assert "dueño" in reasons["1"]
    assert "grande" in reasons["2"]
    assert "malware" in reasons["4"]


def test_documents_nobody_can_download_are_blocked(run):
    drive = FakeDrive([doc("Nota", "1")])
    drive.errors = {"1": ["failed to open: forbidden to download - check sharing permission"] * 9}
    result = run(drive)
    assert (run.waits, result.failed) == ([], {})
    assert "dueño" in result.skipped[0].reason


def test_document_google_refuses_twice_to_export_is_blocked(run):
    refused = "googleapi: got HTTP response code 403 with body: <html>"
    drive = FakeDrive([doc("Enorme", "1")])
    drive.errors = {"1": [refused] * 9}
    result = run(drive)
    assert (run.waits, result.failed) == ([30], {})
    assert "exportar" in result.skipped[0].reason


def test_document_refused_once_is_downloaded(run):
    drive = FakeDrive([doc("Nota", "1")])
    drive.errors = {"1": ["googleapi: got HTTP response code 403 with body: <html>"]}
    result = run(drive)
    assert (result.downloaded, result.failed, result.skipped) == (1, {}, [])


def test_quota_of_one_file_is_reported_without_waiting(run):
    drive = FakeDrive([file("a", "1"), file("b", "2")])
    drive.errors = {"1": ["googleapi: Error 403: quota exceeded, downloadQuotaExceeded"] * 9}
    result = run(drive)
    assert (run.waits, result.downloaded, result.skipped) == ([], 1, [])
    assert "mañana" in result.failed["D/a"]


def test_forms_are_in_the_result(run):
    result = run(FakeDrive([form("Encuesta", "1")]))
    assert [skipped.path for skipped in result.skipped] == ["D/Encuesta"]


def test_silent_loss_is_reported(run):
    drive = FakeDrive([file("a", "1")])
    drive.silently_lost = {"1"}
    result = run(drive)
    assert list(result.failed) == ["D/a"]


def test_fatal_error_stops_retrying(run):
    drive = FakeDrive([file("a", "1")])
    drive.errors = {"1": ["account suspended"] * 9}
    drive.exit_code = 7
    result = run(drive)
    assert (run.waits, result.failed) == ([], {"D/a": "account suspended"})


def test_disk_unplugged_before_copying_writes_nothing(run):
    def unplugged():
        raise DiskError("se desconectó")

    run.check_disk = unplugged
    with pytest.raises(DiskError):
        run(FakeDrive([file("a", "1")]))
    assert not run.root.exists()


def test_disk_unplugged_while_copying_stops(run):
    drive = FakeDrive([file("a", "1"), file("b", "2"), file("B", "3")])
    plugged = True

    def check():
        if not plugged:
            raise DiskError("se desconectó")

    def unplug():
        nonlocal plugged
        plugged = False

    run.check_disk, drive.on_copy = check, unplug
    with pytest.raises(DiskError):
        run(drive)
    assert drive.copies == []
    assert run.waits == []


def test_blocked_store_round_trip(tmp_path):
    store = BlockedStore(tmp_path / "state" / "blocked.json")
    assert store.load() == {}
    store.save({"1": "motivo"})
    assert store.load() == {"1": "motivo"}
