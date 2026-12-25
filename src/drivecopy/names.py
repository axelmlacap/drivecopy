"""Local names for Drive items.

Drive allows several items with the same name in one folder, and exFAT treats names that
differ only in case as the same one. Items that would land on the same path get a suffix
derived from their Drive ID, so every one of them keeps its own stable place on disk.
"""

import hashlib
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from pathlib import PurePosixPath


def collision_key(path: str) -> str:
    """Return a key that is equal for paths the disk cannot tell apart."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", path).casefold())


def suffixed(name: str, drive_id: str, is_dir: bool) -> str:
    """Add the ID-derived suffix to a name, before the extension for files."""
    tag = f" ({hashlib.sha1(drive_id.encode()).hexdigest()[:8]})"
    if is_dir:
        return name + tag
    extension = PurePosixPath(name).suffix
    return name.removesuffix(extension) + tag + extension


def local_names(items: Sequence[tuple[str, str, bool]]) -> list[str]:
    """Return the local name of each sibling, given as (name, Drive ID, is folder)."""
    counts = Counter(collision_key(name) for name, _, _ in items)
    return [
        suffixed(name, drive_id, is_dir) if counts[collision_key(name)] > 1 else name
        for name, drive_id, is_dir in items
    ]


def glob_escape(path: str) -> str:
    """Escape a path so an rclone filter file matches it literally.

    Filter files are read by line and trimmed, so control characters and a trailing space
    become `?`, which matches any single character.
    """
    escaped = re.sub(r"([\\*?\[\]{}])", r"\\\1", path)
    return re.sub(r"[\x00-\x1f\x7f]|\s$", "?", escaped)
