import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from drivecopy import disk
from drivecopy.disk import Disk, external_disks, find_disk, space_needed
from drivecopy.errors import DiskError
from drivecopy.planning import PlannedFile


def block_devices(mountpoint: str | None) -> list[dict]:
    """Return what `lsblk` reports for an internal disk and an external one."""
    external = {
        "uuid": "1234-ABCD",
        "fstype": "exfat",
        "label": "KINGSTON",
        "tran": None,
        "mountpoints": [mountpoint],
    }
    internal = {
        "uuid": "AAAA",
        "fstype": "ext4",
        "label": None,
        "tran": "nvme",
        "mountpoints": ["/"],
    }
    whole = {"uuid": None, "fstype": None, "label": None, "mountpoints": [None]}
    return [
        whole | {"tran": "nvme", "children": [internal]},
        whole | {"tran": "usb", "children": [external]},
    ]


@pytest.fixture
def mounted(monkeypatch, tmp_path) -> Path:
    monkeypatch.setattr(disk, "_block_devices", lambda: block_devices(str(tmp_path)))
    return tmp_path


def test_external_disks_are_the_mounted_usb_ones(mounted, monkeypatch):
    assert external_disks() == [Disk("1234-ABCD", "KINGSTON", "exfat", mounted)]
    monkeypatch.setattr(disk, "_block_devices", lambda: block_devices(None))
    assert external_disks() == []


def test_find_disk(mounted):
    assert find_disk("1234-ABCD").mountpoint == mounted


def test_unmounted_disk(monkeypatch):
    monkeypatch.setattr(disk, "_block_devices", lambda: block_devices(None))
    with pytest.raises(DiskError, match="no está montado"):
        find_disk("1234-ABCD")


def test_unknown_disk(mounted):
    with pytest.raises(DiskError, match="no está conectado"):
        find_disk("0000-0000")


def test_read_only_disk(mounted, monkeypatch):
    monkeypatch.setattr(disk.os, "statvfs", lambda _: SimpleNamespace(f_flag=os.ST_RDONLY))
    with pytest.raises(DiskError, match="solo lectura"):
        find_disk("1234-ABCD")


@pytest.mark.parametrize("label", ["a:b", "disco ", "x?"])
def test_mount_path_that_rclone_would_rewrite(monkeypatch, tmp_path, label):
    path = tmp_path / label
    path.mkdir()
    monkeypatch.setattr(disk, "_block_devices", lambda: block_devices(str(path)))
    with pytest.raises(DiskError, match="nombre del disco"):
        find_disk("1234-ABCD")


def test_real_lsblk_nests_partitions_in_their_disk():
    """Only the disk says it is USB, so a flat list would hide every external partition."""
    devices = disk._block_devices()
    assert any(device.get("children") for device in devices)


def test_space_rounds_up_to_cluster():
    files = [PlannedFile("p", "i", size, None, None) for size in (0, 1, 256, 257, -1)]
    assert space_needed(files, 256) == 0 + 256 + 256 + 512 + 256
