"""The user's configuration file."""

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import tomlkit

from drivecopy.errors import DrivecopyError
from drivecopy.selection import Selection

DEFAULT_FOLDER = "Drive"


@dataclass(frozen=True)
class Config:
    disk_uuid: str
    disk_folder: str
    profiles: dict[str, Selection]


def load_config(path: Path) -> Config:
    """Read and validate the configuration, naming whatever is wrong with it."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DrivecopyError("Falta la configuración. Corré `drivecopy setup`.") from None
    except tomllib.TOMLDecodeError as error:
        raise DrivecopyError(f"{path} no es un TOML válido: {error}") from None

    _reject_unknown(data, {"disk", "profiles"}, path.name)
    disk = _table(data, "disk")
    _reject_unknown(disk, {"uuid", "folder"}, "[disk]")
    uuid = disk.get("uuid")
    if not isinstance(uuid, str) or not uuid:
        raise DrivecopyError(
            "Falta `uuid` en [disk]. Corré `drivecopy setup` para elegir el disco."
        )
    profiles = _table(data, "profiles")
    return Config(
        disk_uuid=uuid,
        disk_folder=_folder(disk.get("folder", DEFAULT_FOLDER)),
        profiles={name: _profile(name, _table(profiles, name)) for name in profiles},
    )


def save_disk(path: Path, uuid: str) -> None:
    """Set the disk, keeping the comments and profiles already in the file."""
    if path.exists():
        document = tomlkit.parse(path.read_text(encoding="utf-8"))
    else:
        document = tomlkit.document()
    disk = document.setdefault("disk", tomlkit.table())
    disk["uuid"] = uuid
    disk.setdefault("folder", DEFAULT_FOLDER)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tomlkit.dumps(document), encoding="utf-8")


def _table(data: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise DrivecopyError(f"`{key}` tiene que ser una sección de la configuración.")
    return value


def _reject_unknown(data: Mapping[str, Any], known: set[str], where: str) -> None:
    if unknown := sorted(set(data) - known):
        raise DrivecopyError(f"No reconozco `{unknown[0]}` en {where}.")


def _folder(value: Any) -> str:
    parts = PurePosixPath(value).parts if isinstance(value, str) else ()
    if not parts or parts[0] == "/" or ".." in parts:
        raise DrivecopyError("`folder` en [disk] tiene que ser una carpeta dentro del disco.")
    return "/".join(parts)


def _profile(name: str, data: Mapping[str, Any]) -> Selection:
    where = f"[profiles.{name}]"
    _reject_unknown(data, {"my_drive", "shared"}, where)
    if not data:
        raise DrivecopyError(f"{where} no elige nada: agregá `my_drive` o `shared`.")
    return Selection(**{key: _paths(value, key, where) for key, value in data.items()})


def _paths(value: Any, key: str, where: str) -> tuple[str, ...]:
    if value == "all":
        return ()
    if isinstance(value, list) and value and all(isinstance(path, str) for path in value):
        return tuple(value)
    raise DrivecopyError(f'`{key}` en {where} tiene que ser "all" o una lista de carpetas.')
