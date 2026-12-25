"""Turns what the user asks for into Drive folders and their place on disk."""

import difflib
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from drivecopy.errors import SelectionError
from drivecopy.names import local_names
from drivecopy.planning import Drive, Target
from drivecopy.rclone import MY_DRIVE_FS, SHARED_FS, Entry, folder_fs


class Origin(Enum):
    """The two places of a Drive account that can be copied."""

    MY_DRIVE = ("Mi unidad", MY_DRIVE_FS)
    SHARED = ("Compartido conmigo", SHARED_FS)

    def __init__(self, label: str, fs: str) -> None:
        self.label = label
        self.fs = fs


@dataclass(frozen=True)
class Selection:
    """Folders to copy from each origin: None is nothing, and an empty tuple is everything."""

    my_drive: tuple[str, ...] | None = None
    shared: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Candidate:
    """A Drive folder that matches the requested path."""

    id: str
    name: str
    dest: str
    owner: str | None = None


Chooser = Callable[[Origin, str, list[Candidate]], list[Candidate]]


def resolve(drive: Drive, origin: Origin, path: str) -> list[Candidate]:
    """Find every folder that matches a path. Drive allows more than one."""
    segments = [segment for segment in path.split("/") if segment]
    if not segments:
        raise SelectionError(f"Para elegir todo {origin.label} usá --all.")
    found = [Candidate("", origin.label, origin.label)]
    for segment in segments:
        listings = [(parent, _children(drive, origin, parent)) for parent in found]
        matches = [
            (parent, entry, name)
            for parent, children in listings
            for entry, name in children
            if _same_name(entry.name, segment)
        ]
        found = [
            Candidate(entry.id, entry.name, f"{parent.dest}/{name}", entry.owner)
            for parent, entry, name in matches
            if entry.is_dir
        ]
        if not found:
            where = listings[0][0].dest
            if matches:
                raise SelectionError(f"«{segment}» en {where} es un archivo, no una carpeta.")
            names = [
                entry.name for _, children in listings for entry, _ in children if entry.is_dir
            ]
            raise SelectionError(_not_found(segment, where, names))
    return found


def targets(
    drive: Drive, selection: Selection, choose: Chooser, *, drive_id: str | None = None
) -> list[Target]:
    """Resolve a selection, asking `choose` about paths that match several folders.

    With `drive_id`, only the folder with that ID is accepted.
    """
    found: dict[str, Target] = {}
    for origin, paths in ((Origin.MY_DRIVE, selection.my_drive), (Origin.SHARED, selection.shared)):
        if paths == ():
            found[origin.label] = Target(origin.fs, origin.label)
        for path in paths or ():
            candidates = resolve(drive, origin, path)
            if drive_id is not None:
                candidates = [found for found in candidates if _has_id(found, drive_id)]
                if not candidates:
                    raise SelectionError(f"Ninguna carpeta «{path}» tiene el ID {drive_id}.")
            if len(candidates) > 1:
                candidates = choose(origin, path, candidates)
            for candidate in candidates:
                found[candidate.dest] = Target(
                    folder_fs(candidate.id), candidate.dest, candidate.id
                )
    return [
        target
        for dest, target in found.items()
        if not any(dest.startswith(f"{other}/") for other in found)
    ]


def _children(drive: Drive, origin: Origin, parent: Candidate) -> list[tuple[Entry, str]]:
    entries = drive.ls(folder_fs(parent.id) if parent.id else origin.fs, owners=True)
    names = local_names([(entry.name, entry.id, entry.is_dir) for entry in entries])
    return list(zip(entries, names, strict=True))


def _has_id(candidate: Candidate, drive_id: str) -> bool:
    return drive_id in candidate.id.split("\t")


def _same_name(left: str, right: str) -> bool:
    return unicodedata.normalize("NFC", left) == unicodedata.normalize("NFC", right)


def _not_found(segment: str, where: str, names: list[str]) -> str:
    message = f"No encontré la carpeta «{segment}» en {where}."
    by_key = {name.casefold(): name for name in names}
    if close := difflib.get_close_matches(segment.casefold(), by_key, n=3):
        options = ", ".join(f"«{by_key[key]}»" for key in close)
        return f"{message} ¿Quisiste decir {options}?"
    return f"{message} Con `drivecopy ls` ves las que hay."
