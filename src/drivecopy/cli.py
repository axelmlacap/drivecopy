"""The drivecopy command."""

import functools
import json
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import typer

from drivecopy.compare import compare
from drivecopy.config import Config, load_config, save_disk
from drivecopy.disk import Disk, external_disks, find_disk, free_and_cluster, space_needed
from drivecopy.errors import AuthError, DiskError, DrivecopyError, SelectionError, UsageError
from drivecopy.names import collision_key
from drivecopy.planning import Plan, PlannedFile, Skipped, Target, build_plan
from drivecopy.rclone import MIN_VERSION, Entry, Rclone, find_rclone, folder_fs
from drivecopy.selection import Candidate, Chooser, Origin, Selection, resolve, targets
from drivecopy.setup import authorize, ensure_rclone, read_credentials, write_rclone_config
from drivecopy.transfer import BlockedStore, Result, download

EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_SKIPPED = 3
EXIT_INTERRUPTED = 130

_LIST_LIMIT = 20
_RESUME_HINT = "Para seguir, repetí el mismo comando: baja solo lo que falta."

app = typer.Typer(
    help="Copia carpetas de Google Drive a un disco externo, y verifica la copia.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)

Paths = Annotated[list[str] | None, typer.Argument(metavar="[CARPETA]...", help="Rutas del Drive.")]
Shared = Annotated[
    bool, typer.Option("--shared", help="Buscar en Compartido conmigo, no en Mi unidad.")
]
All = Annotated[bool, typer.Option("--all", help="Todo Mi unidad, o todo Compartido conmigo.")]
Profile = Annotated[
    str | None, typer.Option("--profile", metavar="NOMBRE", help="Un perfil de config.toml.")
]
DriveId = Annotated[
    str | None,
    typer.Option("--id", metavar="ID", help="Cuál carpeta, si hay varias con esa ruta."),
]


def main() -> None:
    app()


def _command[**P](function: Callable[P, None]) -> Callable[P, None]:
    """Turn errors and Ctrl+C into a message and an exit code."""

    @functools.wraps(function)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            function(*args, **kwargs)
        except DrivecopyError as error:
            typer.secho(f"Error: {error}", err=True, fg="red")
            raise typer.Exit(EXIT_USAGE if isinstance(error, UsageError) else EXIT_FAILED) from None
        except (KeyboardInterrupt, typer.Abort):
            typer.echo("\nCancelado.", err=True)
            raise typer.Exit(EXIT_INTERRUPTED) from None

    return wrapper


@app.command("setup")
@_command
def setup_command() -> None:
    """Instala rclone, autoriza tu cuenta de Google y elige el disco."""
    rclone_config = _config_dir() / "rclone.conf"
    binary = ensure_rclone(_confirm)
    if not (read_credentials(rclone_config) and _confirm("¿Uso el client ID ya guardado?")):
        typer.echo("El README explica cómo crear el client ID en Google Cloud.")
        client_id = typer.prompt("Client ID").strip()
        client_secret = typer.prompt("Client secret (no se muestra)", hide_input=True).strip()
        write_rclone_config(rclone_config, client_id, client_secret)

    typer.echo("Se abre el navegador. Elegí tu cuenta y aceptá el acceso de solo lectura.")
    typer.echo("Google va a avisar que la app no está verificada: es la tuya, podés continuar.")
    authorize(binary, rclone_config)
    entries = _open_drive().ls(Origin.MY_DRIVE.fs)
    typer.secho(f"Cuenta autorizada: veo {len(entries)} elementos en Mi unidad.", fg="green")

    disk = _pick_disk(external_disks())
    save_disk(_config_dir() / "config.toml", disk.uuid)
    typer.secho(f"Disco elegido: {disk.label} ({disk.mountpoint}).", fg="green")
    typer.echo("Listo. Con `drivecopy ls` ves tus carpetas.")


@app.command("ls")
@_command
def ls_command(
    path: Annotated[str | None, typer.Argument(metavar="[CARPETA]", help="Ruta del Drive.")] = None,
    shared: Shared = False,
) -> None:
    """Muestra las carpetas y archivos del Drive."""
    drive = _open_drive()
    origin = Origin.SHARED if shared else Origin.MY_DRIVE
    if path is None:
        _print_folder(drive.ls(origin.fs, owners=True))
        return
    candidates = resolve(drive, origin, path)
    for candidate in candidates:
        if len(candidates) > 1:
            typer.secho(_describe(candidate), bold=True)
        _print_folder(drive.ls(folder_fs(candidate.id), owners=True))


@app.command("download")
@_command
def download_command(
    paths: Paths = None,
    shared: Shared = False,
    everything: All = False,
    profile: Profile = None,
    drive_id: DriveId = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Mostrar qué bajaría, sin escribir nada.")
    ] = False,
) -> None:
    """Baja carpetas del Drive al disco. Repetir el comando reanuda la descarga."""
    config = _config()
    selection = _selection(config, paths, shared, everything, profile, drive_id)
    disk = find_disk(config.disk_uuid)
    root = disk.mountpoint / config.disk_folder
    drive = _open_drive()

    typer.echo("Leyendo el Drive…")
    chosen = targets(drive, selection, _chooser("bajar"), drive_id=drive_id)
    plan = build_plan(drive, chosen)
    pending = compare(plan.files, drive.ls_local(root)).pending
    if dry_run:
        for file in pending:
            typer.echo(f"  {file.path}")
        _print_plan_notes(plan)
        _print_skipped(plan.skipped)
    typer.echo(_summary_before(plan, pending))
    _check_space(disk, pending)
    if dry_run:
        return

    log = _new_log(chosen)
    try:
        result = download(drive, plan, root, log, check_disk=_disk_check(config, disk), sleep=_wait)
    except KeyboardInterrupt:
        done = len(plan.files) - len(compare(plan.files, drive.ls_local(root)).pending)
        typer.echo(f"\nInterrumpido: hay {done} de {_count(len(plan.files))} en el disco.")
        typer.echo(_RESUME_HINT)
        raise typer.Exit(EXIT_INTERRUPTED) from None

    _remember_blocked(plan, result)
    _append(log, {"finished": _now(), **asdict(result), "renamed": plan.renamed})
    _print_plan_notes(plan)
    _print_skipped(result.skipped)
    _print_list("No se pudieron bajar", [f"{p}: {why}" for p, why in result.failed.items()], "red")
    bajados = "bajado" if result.downloaded == 1 else "bajados"
    typer.echo(f"{_count(result.downloaded)} {bajados}; {result.already} ya estaban en el disco.")
    typer.echo(f"Registro: {log}")
    if result.failed:
        typer.echo(_RESUME_HINT)
        raise typer.Exit(EXIT_FAILED)
    if result.skipped:
        raise typer.Exit(EXIT_SKIPPED)


@app.command("verify")
@_command
def verify_command(
    paths: Paths = None,
    shared: Shared = False,
    everything: All = False,
    profile: Profile = None,
    drive_id: DriveId = None,
) -> None:
    """Compara la copia del disco con el Drive, sin modificar nada."""
    config = _config()
    selection = _selection(config, paths, shared, everything, profile, drive_id)
    root = find_disk(config.disk_uuid).mountpoint / config.disk_folder
    drive = _open_drive()

    typer.echo("Leyendo el Drive…")
    chosen = targets(drive, selection, _chooser("verificar"), drive_id=drive_id)
    plan = build_plan(drive, chosen)
    typer.echo("Leyendo el disco para calcular los checksums. Puede tardar varios minutos…")
    local = [
        Entry(**{**asdict(entry), "path": f"{target.dest}/{entry.path}"})
        for target in chosen
        for entry in drive.ls_local(root / target.dest, hashes=True)
    ]
    result = compare(plan.files, local, hashes=True)

    blocked = _blocked_store().load()
    missing = [file for file in result.missing if file.id not in blocked]
    skipped = plan.skipped + [
        Skipped(file.path, file.id, blocked[file.id])
        for file in result.missing
        if file.id in blocked
    ]
    _print_skipped(skipped)
    _print_list("Faltan en el disco", [file.path for file in missing], "red")
    _print_list(
        "Distintos: cambiaron en el Drive después de bajarlos, o se dañaron",
        [file.path for file in result.different],
        "red",
    )
    typer.echo(f"{_count(len(result.ok))} con el mismo contenido que en el Drive.")
    if result.existence_only:
        typer.echo(
            f"{_count(len(result.existence_only))} sin checksum en Google, como los documentos "
            "exportados: comprobé solo que exista en el disco."
        )
    if missing or result.different:
        typer.echo("Para corregirlo, corré `drivecopy download` con la misma selección.")
        raise typer.Exit(EXIT_FAILED)
    if skipped:
        raise typer.Exit(EXIT_SKIPPED)


def _config_dir() -> Path:
    return Path.home() / ".config/drivecopy"


def _state_dir() -> Path:
    return Path.home() / ".local/state/drivecopy"


def _config() -> Config:
    return load_config(_config_dir() / "config.toml")


def _blocked_store() -> BlockedStore:
    return BlockedStore(_state_dir() / "blocked.json")


def _open_drive() -> Rclone:
    binary = find_rclone()
    if binary is None:
        raise DrivecopyError("rclone no está instalado. Corré `drivecopy setup`.")
    rclone_config = _config_dir() / "rclone.conf"
    if not rclone_config.exists():
        raise AuthError
    drive = Rclone(binary, rclone_config)
    if drive.version() < MIN_VERSION:
        raise DrivecopyError("La versión de rclone es vieja. Corré `drivecopy setup`.")
    return drive


def _confirm(question: str) -> bool:
    while True:
        answer = typer.prompt(f"{question} [S/n]", default="s", show_default=False)
        if (key := answer.strip().lower()) in {"s", "si", "sí", "n", "no"}:
            return key.startswith("s")


def _pick_disk(disks: list[Disk]) -> Disk:
    if not disks:
        raise DiskError(
            "No encuentro un disco externo montado. Conectalo y corré `drivecopy setup` de nuevo; "
            "la autorización ya quedó guardada."
        )
    typer.echo("Discos externos:")
    for number, disk in enumerate(disks, 1):
        typer.echo(f"  {number}) {disk.label or disk.uuid}  ({disk.fstype}, {disk.mountpoint})")
    while True:
        answer = typer.prompt("¿En cuál guardo la copia?", default="1").strip()
        if answer.isdecimal() and 1 <= int(answer) <= len(disks):
            return disks[int(answer) - 1]


def _interactive() -> bool:
    return sys.stdin.isatty()


def _selection(
    config: Config,
    paths: Sequence[str] | None,
    shared: bool,
    everything: bool,
    profile: str | None,
    drive_id: str | None,
) -> Selection:
    if sum((bool(paths), everything, profile is not None)) != 1:
        raise UsageError(
            "Elegí una de estas opciones: una o más carpetas, --all para todo, "
            "o --profile para un perfil guardado."
        )
    if drive_id is not None and len(paths or ()) != 1:
        raise UsageError("--id se usa con una sola carpeta.")
    if profile is None:
        chosen = tuple(paths or ())
        return Selection(shared=chosen) if shared else Selection(my_drive=chosen)
    if shared:
        raise UsageError("--shared no se combina con --profile: el perfil ya lo define.")
    if profile not in config.profiles:
        known = ", ".join(config.profiles) or "ninguno"
        raise SelectionError(f"No existe el perfil «{profile}». Perfiles guardados: {known}.")
    return config.profiles[profile]


def _chooser(verb: str) -> Chooser:
    def choose(origin: Origin, path: str, candidates: list[Candidate]) -> list[Candidate]:
        typer.echo(f"«{path}» coincide con {len(candidates)} carpetas en {origin.label}:")
        for number, candidate in enumerate(candidates, 1):
            typer.echo(f"  {number}) {_describe(candidate)}")
        if not _interactive():
            typer.echo("Uso todas, cada una con su sufijo. Con --id podés elegir una.")
            return candidates
        numbers = [str(number) for number in range(1, len(candidates) + 1)]
        while True:
            question = f"¿Cuál querés {verb}? [T = todas, {', '.join(numbers)}]"
            answer = typer.prompt(question, default="T").strip()
            if answer.upper() == "T":
                return candidates
            if answer in numbers:
                return [candidates[int(answer) - 1]]

    return choose


def _disk_check(config: Config, disk: Disk) -> Callable[[], None]:
    def check() -> None:
        try:
            moved = find_disk(config.disk_uuid).mountpoint != disk.mountpoint
        except DiskError as error:
            raise DiskError(f"{error} {_RESUME_HINT}") from None
        if moved:
            raise DiskError(f"El disco se desconectó y volvió a montarse. {_RESUME_HINT}")

    return check


def _wait(seconds: float) -> None:
    typer.echo(f"Quedaron archivos sin bajar. Reintento en {seconds:.0f} s…")
    time.sleep(seconds)


def _check_space(disk: Disk, pending: list[PlannedFile]) -> None:
    free, cluster = free_and_cluster(disk)
    needed = space_needed(pending, cluster)
    if needed > free:
        raise DiskError(
            f"No entra en {disk.mountpoint}: hacen falta {_size(needed)} y hay {_size(free)} "
            f"libres. Faltan {_size(needed - free)}."
        )


def _remember_blocked(plan: Plan, result: Result) -> None:
    store = _blocked_store()
    selected = {file.id for file in plan.files}
    blocked = {
        drive_id: reason for drive_id, reason in store.load().items() if drive_id not in selected
    }
    blocked |= {item.id: item.reason for item in result.skipped if item.id in selected}
    store.save(blocked)


def _new_log(chosen: list[Target]) -> Path:
    log = _state_dir() / "logs" / f"{datetime.now():%Y-%m-%dT%H-%M-%S}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    started = {"started": _now(), "drivecopy": version("drivecopy")}
    _append(log, started | {"targets": [target.dest for target in chosen]})
    return log


def _append(log: Path, record: dict) -> None:
    with log.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record, ensure_ascii=False) + "\n")


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _summary_before(plan: Plan, pending: list[PlannedFile]) -> str:
    size = _size(sum(max(file.size, 0) for file in pending))
    unknown = sum(file.size < 0 for file in pending)
    text = f"{_count(len(plan.files))} en la selección; faltan {len(pending)} ({size})."
    if unknown:
        text += f" De {unknown}, exportados de Google, no se conoce el tamaño."
    return text


def _print_folder(entries: list[Entry]) -> None:
    keys = [collision_key(entry.name) for entry in entries]
    for entry in sorted(entries, key=lambda entry: (not entry.is_dir, collision_key(entry.name))):
        line = f"{entry.name}/" if entry.is_dir else entry.name
        if not entry.is_dir and entry.size >= 0:
            line += f"  {_size(entry.size)}"
        if keys.count(collision_key(entry.name)) > 1:
            line += f"  (de {entry.owner or 'dueño desconocido'}, ID {_plain_id(entry.id)})"
        typer.echo(line)


def _describe(candidate: Candidate) -> str:
    owner = candidate.owner or "dueño desconocido"
    return f"{candidate.dest}  (de {owner}, ID {_plain_id(candidate.id)})"


def _plain_id(drive_id: str) -> str:
    """Return an ID the user can type. A shortcut has its own, after the one of its target."""
    return drive_id.rpartition("\t")[2]


def _print_plan_notes(plan: Plan) -> None:
    _print_list("Con nombre repetido, guardados con un sufijo", plan.renamed)


def _print_skipped(skipped: list[Skipped]) -> None:
    lines = [f"{item.path}: {item.reason}" for item in skipped]
    _print_list("Google no deja bajar estos archivos", lines, "yellow")


def _print_list(title: str, lines: Iterable[str], color: str | None = None) -> None:
    lines = list(lines)
    if not lines:
        return
    typer.secho(f"{title} ({len(lines)}):", fg=color)
    for line in lines[:_LIST_LIMIT]:
        typer.echo(f"  {line}")
    if len(lines) > _LIST_LIMIT:
        typer.echo(f"  … y {len(lines) - _LIST_LIMIT} más.")


def _count(number: int) -> str:
    return f"{number} archivo" if number == 1 else f"{number} archivos"


def _size(size: float) -> str:
    for unit in ("B", "kB", "MB"):
        if size < 1000:
            return f"{size:.0f} {unit}"
        size /= 1000
    return f"{size:.1f} GB"
