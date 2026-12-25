"""One-time setup: rclone, access to Google, and nothing that leaks the client secret."""

import configparser
import hashlib
import io
import os
import platform
import re
import subprocess
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

from drivecopy.errors import DrivecopyError
from drivecopy.rclone import MIN_VERSION, REMOTE, Rclone, find_rclone

RCLONE_VERSION = "v1.76.1"
RCLONE_SHA256 = "76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4d8ce8f1024ffa6c31"
_PACKAGE = f"rclone-{RCLONE_VERSION}-linux-amd64"
_URL = f"https://downloads.rclone.org/{RCLONE_VERSION}/{_PACKAGE}.zip"


def ensure_rclone(confirm: Callable[[str], bool]) -> Path:
    """Return a recent rclone, installing it for this user if there is none."""
    found = find_rclone()
    if found is not None and Rclone(found, Path(os.devnull)).version() >= MIN_VERSION:
        return found
    if platform.machine() != "x86_64":
        raise DrivecopyError("Instalá rclone 1.76 o posterior desde https://rclone.org/downloads/.")
    dest = Path.home() / ".local/bin/rclone"
    if not confirm(f"Hace falta rclone {RCLONE_VERSION}. ¿Lo instalo en {dest}?"):
        raise DrivecopyError("Sin rclone no puedo seguir.")
    install_rclone(_fetch(_URL), dest)
    return dest


def install_rclone(data: bytes, dest: Path) -> None:
    """Install rclone from its official package, if it is the expected one."""
    if hashlib.sha256(data).hexdigest() != RCLONE_SHA256:
        raise DrivecopyError("El SHA-256 del paquete de rclone no coincide. No instalé nada.")
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        binary = package.read(f"{_PACKAGE}/rclone")
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(f"{dest.name}.partial")
    partial.write_bytes(binary)
    partial.chmod(0o755)
    partial.replace(dest)


def read_credentials(path: Path) -> tuple[str, str] | None:
    """Return the client ID and secret already saved, if any."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(path, encoding="utf-8")
    if not parser.has_section(REMOTE):
        return None
    remote = parser[REMOTE]
    client_id, client_secret = remote.get("client_id", ""), remote.get("client_secret", "")
    return (client_id, client_secret) if client_id and client_secret else None


def write_rclone_config(path: Path, client_id: str, client_secret: str) -> None:
    """Save the credentials where only this user can read them, with read-only access."""
    if not re.fullmatch(r"[\w-]+\.apps\.googleusercontent\.com", client_id):
        raise DrivecopyError("El client ID tiene que terminar en .apps.googleusercontent.com.")
    if not re.fullmatch(r"[\w-]+", client_secret):
        raise DrivecopyError("El client secret no tiene la forma esperada. Copialo de nuevo.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(
            f"[{REMOTE}]\ntype = drive\nscope = drive.readonly\n"
            f"client_id = {client_id}\nclient_secret = {client_secret}\n"
        )


def authorize(binary: Path, config: Path) -> None:
    """Open the browser so the user grants access. rclone reads the credentials from its file."""
    command = [binary, "config", "reconnect", f"{REMOTE}:", "--auto-confirm", "--config", config]
    if subprocess.run(command, check=False).returncode != 0:
        raise DrivecopyError(
            "Google no completó la autorización. Corré `drivecopy setup` de nuevo."
        )


def _fetch(url: str) -> bytes:
    # The rclone site rejects Python's default user agent.
    request = urllib.request.Request(url, headers={"User-Agent": "drivecopy"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()
    except (urllib.error.URLError, TimeoutError) as error:
        raise DrivecopyError(f"No pude descargar rclone: {error}") from None
