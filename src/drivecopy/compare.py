"""Compares what should be on disk with what is there."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from drivecopy.names import collision_key
from drivecopy.planning import PlannedFile
from drivecopy.rclone import Entry

# exFAT rounds modification times, and moves the ones out of its range to the nearest limit.
_TIME_TOLERANCE_SECONDS = 2
_EXFAT_RANGE = (
    datetime(1980, 1, 1, tzinfo=UTC).timestamp(),
    datetime(2107, 12, 31, 23, 59, 59, tzinfo=UTC).timestamp(),
)


@dataclass
class Comparison:
    ok: list[PlannedFile] = field(default_factory=list)
    missing: list[PlannedFile] = field(default_factory=list)
    different: list[PlannedFile] = field(default_factory=list)
    existence_only: list[PlannedFile] = field(default_factory=list)
    """Files on disk whose content Google gives no checksum to compare with."""

    @property
    def pending(self) -> list[PlannedFile]:
        return self.missing + self.different


def compare(
    files: Iterable[PlannedFile], local: Iterable[Entry], *, hashes: bool = False
) -> Comparison:
    """Classify each planned file, by size and time or by size and MD5."""
    on_disk = {collision_key(entry.path): entry for entry in local if not entry.is_dir}
    result = Comparison()
    for file in files:
        entry = on_disk.get(collision_key(file.path))
        if entry is None:
            result.missing.append(file)
        elif file.size >= 0 and file.size != entry.size:
            result.different.append(file)
        elif not hashes:
            late = abs(_storable(file.mod_time) - _storable(entry.mod_time))
            (result.ok if late <= _TIME_TOLERANCE_SECONDS else result.different).append(file)
        elif file.md5 is None:
            result.existence_only.append(file)
        else:
            (result.ok if file.md5 == entry.md5 else result.different).append(file)
    return result


def _storable(time: datetime) -> float:
    earliest, latest = _EXFAT_RANGE
    return min(max(time.timestamp(), earliest), latest)
