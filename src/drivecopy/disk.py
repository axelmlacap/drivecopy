"""Finding the external disk, and measuring what fits in it."""

import json
import os
import re
import subprocess
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from drivecopy.errors import DiskError
from drivecopy.planning import PlannedFile

# rclone replaces these in destination paths, so it would write next to the disk, not in it.
_REWRITTEN = re.compile(r'[<>:"\\|?*\x00-\x1f\x7f]|[ .](?:/|$)')


@dataclass(frozen=True)
class Disk:
    """A mounted partition."""

    uuid: str
    label: str
    fstype: str
    mountpoint: Path


def external_disks() -> list[Disk]:
    """Return the mounted partitions of USB disks."""
    return [
        _disk(device, mountpoint)
        for device, transport in _walk(_block_devices())
        if transport == "usb" and device["uuid"] and (mountpoint := _mountpoint(device))
    ]


def find_disk(uuid: str) -> Disk:
    """Return the disk with that UUID, ready to be written to."""
    found = [device for device, _ in _walk(_block_devices()) if device["uuid"] == uuid]
    if not found:
        raise DiskError(
            f"El disco {uuid} no está conectado. "
            "Si lo cambiaste o formateaste, corré `drivecopy setup` para elegirlo de nuevo."
        )
    mountpoint = next(filter(None, map(_mountpoint, found)), None)
    if mountpoint is None:
        raise DiskError(f"El disco {uuid} está conectado pero no está montado. Abrilo en Archivos.")
    if _REWRITTEN.search(str(mountpoint)):
        raise DiskError(
            f"No puedo usar {mountpoint}: el nombre del disco tiene caracteres que Windows no "
            "acepta, o termina en espacio o punto. Cambiale el nombre."
        )
    if os.statvfs(mountpoint).f_flag & os.ST_RDONLY:
        raise DiskError(f"El disco {mountpoint} está montado como solo lectura.")
    return _disk(found[0], mountpoint)


def free_and_cluster(disk: Disk) -> tuple[int, int]:
    """Return the free bytes, and the size of the blocks files are stored in."""
    stats = os.statvfs(disk.mountpoint)
    return stats.f_bavail * stats.f_frsize, stats.f_frsize


def space_needed(files: Iterable[PlannedFile], cluster: int) -> int:
    """Return the bytes the files take on disk. An unknown size counts as one block."""
    return sum(cluster if file.size < 0 else -(-file.size // cluster) * cluster for file in files)


def _block_devices() -> list[dict]:
    command = ["lsblk", "--json", "--output", "NAME,UUID,FSTYPE,LABEL,TRAN,MOUNTPOINTS"]
    output = subprocess.run(command, capture_output=True, text=True, check=True).stdout
    return json.loads(output)["blockdevices"]


def _walk(devices: list[dict], transport: str | None = None) -> Iterator[tuple[dict, str | None]]:
    """Yield every device with the transport of the disk it belongs to."""
    for device in devices:
        own = device["tran"] or transport
        yield device, own
        yield from _walk(device.get("children", []), own)


def _mountpoint(device: dict) -> Path | None:
    return next((Path(path) for path in device["mountpoints"] if path), None)


def _disk(device: dict, mountpoint: Path) -> Disk:
    return Disk(device["uuid"], device["label"] or "", device["fstype"] or "", mountpoint)
