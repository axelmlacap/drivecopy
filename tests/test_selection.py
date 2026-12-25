import pytest
from fake_drive import FakeDrive, file, folder, shortcut

from drivecopy.errors import SelectionError
from drivecopy.names import suffixed
from drivecopy.planning import Target
from drivecopy.rclone import MY_DRIVE_FS, SHARED_FS, folder_fs
from drivecopy.selection import Origin, Selection, resolve, targets

F1, F2 = suffixed("Fotos", "f1", True), suffixed("Fotos", "f2", True)


def everything(origin, path, candidates):
    return candidates


@pytest.mark.parametrize("path", ["José/2024", "/José/2024/", "José//2024"])
def test_trailing_slash_and_unicode_form(path):
    drive = FakeDrive([folder("José", "j", folder("2024", "y"))])
    [found] = resolve(drive, Origin.MY_DRIVE, path)
    assert (found.id, found.dest) == ("y", "Mi unidad/José/2024")


def test_ambiguous_path_returns_all_with_suffix_and_owner():
    drive = FakeDrive(
        shared=[folder("Fotos", "f1", owner="ana@x"), folder("Fotos", "f2", owner="luis@x")]
    )
    found = resolve(drive, Origin.SHARED, "Fotos")
    assert [(item.id, item.owner, item.dest) for item in found] == [
        ("f1", "ana@x", f"Compartido conmigo/{F1}"),
        ("f2", "luis@x", f"Compartido conmigo/{F2}"),
    ]


def test_ambiguity_in_a_parent_folder():
    drive = FakeDrive(
        [folder("Fotos", "f1", folder("2024", "a")), folder("Fotos", "f2", folder("2024", "b"))]
    )
    found = resolve(drive, Origin.MY_DRIVE, "Fotos/2024")
    assert [item.dest for item in found] == [f"Mi unidad/{F1}/2024", f"Mi unidad/{F2}/2024"]


def test_suffix_applies_when_sibling_differs_only_in_case():
    drive = FakeDrive([folder("Fotos", "f1"), folder("fotos", "f2")])
    [found] = resolve(drive, Origin.MY_DRIVE, "Fotos")
    assert found.dest == f"Mi unidad/{F1}"


def test_unknown_path_suggests_close_names():
    drive = FakeDrive([folder("Fotos", "f1"), folder("Trabajo", "t")])
    with pytest.raises(SelectionError, match="Fotos"):
        resolve(drive, Origin.MY_DRIVE, "Foto")


def test_unknown_subfolder_says_where_it_looked():
    drive = FakeDrive([folder("Fotos", "f1")])
    with pytest.raises(SelectionError, match=r"zzz.*Mi unidad/Fotos"):
        resolve(drive, Origin.MY_DRIVE, "Fotos/zzz")


def test_file_path_is_rejected_clearly():
    drive = FakeDrive([file("a.pdf", "1")])
    with pytest.raises(SelectionError, match="es un archivo"):
        resolve(drive, Origin.MY_DRIVE, "a.pdf")


def test_blank_path_is_rejected():
    with pytest.raises(SelectionError, match="--all"):
        resolve(FakeDrive(), Origin.MY_DRIVE, "/")


def test_folder_shortcut_can_be_selected():
    target = folder("Obra", "o", folder("Planos", "p"))
    drive = FakeDrive([shortcut("Atajo", "s", target)], shared=[target])
    [found] = resolve(drive, Origin.MY_DRIVE, "Atajo/Planos")
    assert (found.id, found.dest) == ("p", "Mi unidad/Atajo/Planos")


def test_everything_of_both_origins():
    found = targets(FakeDrive(), Selection(my_drive=(), shared=()), everything)
    assert found == [Target(MY_DRIVE_FS, "Mi unidad"), Target(SHARED_FS, "Compartido conmigo")]


def test_nested_targets_are_merged():
    drive = FakeDrive([folder("A", "a", folder("B", "b")), folder("AB", "ab")])
    selection = Selection(my_drive=("A/B", "A", "A/", "AB"), shared=None)
    assert targets(drive, selection, everything) == [
        Target(folder_fs("a"), "Mi unidad/A", "a"),
        Target(folder_fs("ab"), "Mi unidad/AB", "ab"),
    ]


def test_chooser_is_asked_only_when_ambiguous():
    drive = FakeDrive([folder("Fotos", "f1"), folder("Fotos", "f2"), folder("X", "x")])
    asked = []

    def choose(origin, path, candidates):
        asked.append((origin, path))
        return candidates[1:]

    found = targets(drive, Selection(my_drive=("Fotos", "X"), shared=None), choose)
    assert asked == [(Origin.MY_DRIVE, "Fotos")]
    assert [target.id for target in found] == ["f2", "x"]
