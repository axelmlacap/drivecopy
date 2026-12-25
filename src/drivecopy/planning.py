"""Turns a Drive listing into copy jobs that lose nothing on the way to disk.

rclone copies a folder by name, so of two items with the same name it copies the first and
ignores the other. Those items are excluded from the folder copy and handled by Drive ID.

The same goes for a folder that shows up at several paths, like one with a shortcut to it: a
recursive listing can show its contents at only one of them, and the others as empty.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from drivecopy.names import glob_escape, local_names
from drivecopy.rclone import Entry, folder_fs

_DANGLING_SHORTCUT = "application/vnd.google-apps.shortcut.dangling"


class Drive(Protocol):
    def ls(
        self,
        fs: str,
        *,
        recursive: bool = False,
        owners: bool = False,
        hashes: bool = False,
        all_docs: bool = False,
    ) -> list[Entry]: ...


@dataclass(frozen=True)
class Target:
    """A Drive folder to copy, and its place inside the backup folder."""

    fs: str
    dest: str
    id: str = ""


@dataclass(frozen=True)
class PlannedFile:
    """A file that has to be on disk. `path` is relative to the backup folder."""

    path: str
    id: str
    size: int
    mod_time: datetime
    md5: str | None


@dataclass(frozen=True)
class TreeJob:
    """A folder copied by rclone, except for the excluded patterns."""

    fs: str
    dest: str
    excludes: tuple[str, ...]
    files: tuple[PlannedFile, ...]


@dataclass(frozen=True)
class FileJob:
    """A file copied by ID because its name collides with another one."""

    file: PlannedFile


@dataclass(frozen=True)
class Skipped:
    """Something in Drive that cannot be downloaded, and why."""

    path: str
    id: str
    reason: str


@dataclass
class Plan:
    trees: list[TreeJob] = field(default_factory=list)
    singles: list[FileJob] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    renamed: list[str] = field(default_factory=list)
    """Local paths that got a suffix."""

    @property
    def files(self) -> list[PlannedFile]:
        in_trees = [planned for tree in self.trees for planned in tree.files]
        return in_trees + [job.file for job in self.singles]


def build_plan(drive: Drive, targets: Iterable[Target]) -> Plan:
    """List every target and decide how each of its files gets to disk."""
    plan = Plan()
    for target in targets:
        _plan_tree(drive, plan, target, (_actual_id(target.id),))
    return plan


def _plan_tree(drive: Drive, plan: Plan, target: Target, ancestors: tuple[str, ...]) -> None:
    entries = drive.ls(target.fs, recursive=True, hashes=True)
    downloadable = {entry.id for entry in entries}
    every_doc = drive.ls(target.fs, recursive=True, all_docs=True)
    siblings = _by_parent(entries)
    folders = {(entry.path, entry.id) for entry in entries if entry.is_dir}
    times_listed = Counter(_actual_id(drive_id) for _, drive_id in folders)
    unexportable = _by_parent(entry for entry in every_doc if entry.id not in downloadable)

    excludes: list[str] = []
    files: list[PlannedFile] = []

    def visit(parent: str, ancestors: tuple[str, ...]) -> None:
        for entry in unexportable[parent]:
            reason = "este tipo de documento de Google no se puede exportar"
            plan.skipped.append(Skipped(f"{target.dest}/{entry.path}", entry.id, reason))
        children = siblings[parent]
        names = local_names([(entry.name, entry.id, entry.is_dir) for entry in children])
        for entry, name in zip(children, names, strict=True):
            dest = "/".join(part for part in (target.dest, parent, name) if part)
            collides = name != entry.name
            pattern = f"/{glob_escape(entry.path)}"
            if entry.mime == _DANGLING_SHORTCUT:
                excludes.append(pattern)
                plan.skipped.append(Skipped(dest, entry.id, "es un acceso directo roto"))
            elif entry.is_dir:
                actual_id = _actual_id(entry.id)
                chain = (*ancestors, actual_id)
                if actual_id in ancestors:
                    excludes.append(f"{pattern}/**")
                    plan.skipped.append(Skipped(dest, entry.id, "es un acceso directo circular"))
                    continue
                if not collides and times_listed[actual_id] == 1:
                    visit(entry.path, chain)
                    continue
                excludes.append(f"{pattern}/**")
                if collides:
                    plan.renamed.append(dest)
                _plan_tree(drive, plan, Target(folder_fs(entry.id), dest, entry.id), chain)
            else:
                planned = PlannedFile(dest, entry.id, entry.size, entry.mod_time, entry.md5)
                if collides:
                    excludes.append(pattern)
                    plan.renamed.append(dest)
                    plan.singles.append(FileJob(planned))
                else:
                    files.append(planned)

    visit("", ancestors)
    # Colliding items may share a path, and so a pattern.
    unique = tuple(dict.fromkeys(excludes))
    plan.trees.append(TreeJob(target.fs, target.dest, unique, tuple(files)))


def _by_parent(entries: Iterable[Entry]) -> dict[str, Sequence[Entry]]:
    grouped: dict[str, dict[tuple[str, str], Entry]] = defaultdict(dict)
    for entry in entries:
        parent = entry.path.rpartition("/")[0]
        grouped[parent][entry.path, entry.id] = entry
    return defaultdict(list, {parent: list(found.values()) for parent, found in grouped.items()})


def _actual_id(drive_id: str) -> str:
    return drive_id.partition("\t")[0]
