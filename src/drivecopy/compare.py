"""Compares what should be on disk with what is there."""

from collections.abc import Iterable
from dataclasses import dataclass, field

from drivecopy.names import collision_key
from drivecopy.planning import PlannedFile
from drivecopy.rclone import Entry

# exFAT rounds modification times.
_TIME_TOLERANCE_SECONDS = 2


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
            late = abs((file.mod_time - entry.mod_time).total_seconds())
            (result.ok if late <= _TIME_TOLERANCE_SECONDS else result.different).append(file)
        elif file.md5 is None:
            result.existence_only.append(file)
        else:
            (result.ok if file.md5 == entry.md5 else result.different).append(file)
    return result
