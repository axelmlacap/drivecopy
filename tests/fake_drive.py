"""In-memory Drive that behaves like rclone's Drive backend, including its rough edges.

- Copying a folder ignores the second item with the same name, without failing.
- Listing recursively merges the contents of folders with the same name.
- Listing recursively shows the contents of a folder reachable by two paths (itself and a
  shortcut) at one of them only. The other one looks empty. Copying is not affected.
- Google documents get an export extension, unless every document is requested.
"""

import hashlib
import os
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from drivecopy.names import collision_key
from drivecopy.rclone import MY_DRIVE_FS, SHARED_FS, CopyRun, Entry

WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
FOLDER = "inode/directory"
DOC = "application/vnd.google-apps.document"
FORM = "application/vnd.google-apps.form"
DANGLING = "application/vnd.google-apps.shortcut.dangling"


@dataclass
class Node:
    name: str
    id: str
    mime: str = "application/octet-stream"
    content: bytes = b""
    children: list["Node"] = field(default_factory=list)
    owner: str = "yo@example.com"
    mod_time: datetime = WHEN

    @property
    def is_dir(self) -> bool:
        return self.mime == FOLDER


def folder(name: str, drive_id: str, *children: Node, owner: str = "yo@example.com") -> Node:
    return Node(name, drive_id, FOLDER, children=list(children), owner=owner)


def file(name: str, drive_id: str, content: str = "x") -> Node:
    return Node(name, drive_id, content=content.encode())


def doc(name: str, drive_id: str) -> Node:
    return Node(name, drive_id, DOC, content=b"exported")


def form(name: str, drive_id: str) -> Node:
    return Node(name, drive_id, FORM)


def shortcut(name: str, drive_id: str, target: Node) -> Node:
    node = Node(name, f"{target.id}\t{drive_id}", target.mime, target.content)
    node.children = target.children
    return node


class FakeDrive:
    """Implements the interface of `Rclone` over in-memory folders and a real disk."""

    def __init__(self, my_drive: Sequence[Node] = (), shared: Sequence[Node] = ()) -> None:
        self.my_drive = folder("", "root", *my_drive)
        self.shared = folder("", "shared", *shared)
        self.errors: dict[str, list[str]] = {}
        """Messages to fail with, by Drive ID: one per attempt."""
        self.silently_lost: set[str] = set()
        self.exit_code: int | None = None
        self.copies: list[str] = []
        """Drive IDs of the files written, in order."""
        self.on_copy = lambda: None

    def ls(self, fs, *, recursive=False, owners=False, hashes=False, all_docs=False) -> list[Entry]:
        return list(self._walk(self._root(fs), "", recursive, all_docs, (), set()))

    def ls_local(self, path: Path, *, hashes: bool = False) -> list[Entry]:
        entries = []
        for item in sorted(path.rglob("*")):
            stat = item.stat()
            md5 = hashlib.md5(item.read_bytes()).hexdigest() if hashes and item.is_file() else None
            entries.append(
                Entry(
                    path=str(item.relative_to(path)),
                    name=item.name,
                    id="",
                    is_dir=item.is_dir(),
                    size=stat.st_size,
                    mod_time=datetime.fromtimestamp(stat.st_mtime, UTC),
                    md5=md5,
                )
            )
        return entries

    def copy_tree(
        self, src_fs: str, dst: Path, excludes: Sequence[str], log: Path, *, watch=lambda: None
    ) -> CopyRun:
        self.on_copy()
        watch()
        patterns = [_to_regex(pattern) for pattern in excludes]
        errors: dict[str, str] = {}
        self._copy_folder(self._root(src_fs), "", dst, patterns, errors)
        return self._run(errors)

    def copy_id(self, drive_id: str, dst_file: Path, log: Path, *, watch=lambda: None) -> CopyRun:
        self.on_copy()
        watch()
        errors: dict[str, str] = {}
        self._write(self._find(drive_id), "", dst_file, errors)
        return self._run(errors)

    def _run(self, errors: dict[str, str]) -> CopyRun:
        code = self.exit_code if self.exit_code is not None else int(bool(errors))
        return CopyRun(code, errors)

    def _root(self, fs: str) -> Node:
        if fs == MY_DRIVE_FS:
            return self.my_drive
        if fs == SHARED_FS:
            return self.shared
        match = re.search(r"root_folder_id=([^:]+):", fs)
        assert match is not None, fs
        return self._find(match[1])

    def _find(self, drive_id: str) -> Node:
        pending, seen = [self.my_drive, self.shared], set()
        while pending:
            node = pending.pop()
            if node.id == drive_id:
                return node
            if id(node) not in seen:
                seen.add(id(node))
                pending += node.children
        raise AssertionError(f"unknown ID {drive_id}")

    def _walk(self, parent, prefix, recursive, all_docs, ancestors, listed) -> Iterator[Entry]:
        ancestors = (*ancestors, parent.id.partition("\t")[0])
        for node in parent.children:
            target, _, link = node.id.partition("\t")
            if link and target in ancestors:
                continue
            if node.mime == FORM and not all_docs:
                continue
            name = f"{node.name}.docx" if node.mime == DOC and not all_docs else node.name
            regular = not node.is_dir and node.mime not in {DOC, FORM, DANGLING}
            yield Entry(
                path=prefix + name,
                name=name,
                id=node.id,
                is_dir=node.is_dir,
                size=len(node.content) if regular else -1,
                mod_time=node.mod_time,
                mime=node.mime,
                md5=hashlib.md5(node.content).hexdigest() if regular else None,
                owner=node.owner,
            )
            if node.is_dir and recursive and target not in listed:
                listed.add(target)
                yield from self._walk(node, f"{prefix}{name}/", True, all_docs, ancestors, listed)

    def _copy_folder(self, parent, prefix, dst, patterns, errors, ancestors=()) -> None:
        ancestors = (*ancestors, parent.id.partition("\t")[0])
        dst.mkdir(parents=True, exist_ok=True)
        seen = set()
        for node in parent.children:
            target, _, link = node.id.partition("\t")
            if node.mime == FORM or (link and target in ancestors):
                continue
            name = f"{node.name}.docx" if node.mime == DOC else node.name
            path = prefix + name
            probe = f"/{path}/" if node.is_dir else f"/{path}"
            if any(pattern.fullmatch(probe) for pattern in patterns):
                continue
            key = (collision_key(name), node.is_dir)
            if key in seen:
                continue
            seen.add(key)
            if node.is_dir:
                self._copy_folder(node, f"{path}/", dst / name, patterns, errors, ancestors)
            else:
                self._write(node, path, dst / name, errors)

    def _write(self, node: Node, path: str, dst: Path, errors: dict[str, str]) -> None:
        if dst.exists():
            stat = dst.stat()
            same_time = abs(stat.st_mtime - node.mod_time.timestamp()) < 2
            if same_time and stat.st_size == len(node.content):
                return
        if self.errors.get(node.id):
            errors[path] = self.errors[node.id].pop(0)
            return
        if node.id in self.silently_lost:
            return
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(node.content)
        os.utime(dst, (node.mod_time.timestamp(),) * 2)
        self.copies.append(node.id)


def _to_regex(pattern: str) -> re.Pattern[str]:
    tokens = re.findall(r"\\.|\*\*|.", pattern, re.DOTALL)
    wildcards = {"**": ".*", "*": "[^/]*", "?": "[^/]"}
    return re.compile(
        "".join(wildcards.get(token) or re.escape(token[-1]) for token in tokens), re.DOTALL
    )
