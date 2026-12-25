from pathlib import Path

import pytest

from drivecopy.config import load_config, save_disk
from drivecopy.errors import DrivecopyError
from drivecopy.selection import Selection

EXAMPLE = """\
# mis cosas
[disk]
uuid = "1234-ABCD"
folder = "Drive"

[profiles.viajes]
my_drive = ["Fotos/Viajes", "Documentos/Viajes"]
shared = ["Fotos de Ana"]

[profiles.todo]
my_drive = "all"
"""


@pytest.fixture
def path(tmp_path: Path) -> Path:
    path = tmp_path / "config" / "config.toml"
    path.parent.mkdir()
    path.write_text(EXAMPLE)
    return path


def test_example_from_the_design(path):
    config = load_config(path)
    assert (config.disk_uuid, config.disk_folder) == ("1234-ABCD", "Drive")
    assert config.profiles["viajes"] == Selection(
        my_drive=("Fotos/Viajes", "Documentos/Viajes"), shared=("Fotos de Ana",)
    )
    assert config.profiles["todo"] == Selection(my_drive=(), shared=None)


def test_missing_file_asks_for_setup(tmp_path):
    with pytest.raises(DrivecopyError, match="drivecopy setup"):
        load_config(tmp_path / "config.toml")


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ('[disk]\nuuid = "1"\n[profiles.a]\nshraed = "all"\n', "shraed"),
        ('[disk]\nuuid = "1"\n[profiles.a]\nshared = "todo"\n', "shared"),
        ('[disk]\nuuid = "1"\n[profiles.a]\nshared = []\n', "shared"),
        ('[disk]\nuuid = "1"\n[profiles.a]\n', "profiles.a"),
        ('[disk]\nuuid = "1"\nfolder = "../x"\n', "folder"),
        ('[disk]\nuuid = "1"\nfolder = "/x"\n', "folder"),
        ("[disk]\nuuid = 1\n", "uuid"),
        ("[disk\n", "config.toml"),
        ('disco = "1"\n[disk]\nuuid = "1"\n', "disco"),
    ],
)
def test_mistakes_are_named(path, text, named):
    path.write_text(text)
    with pytest.raises(DrivecopyError, match=named):
        load_config(path)


def test_save_disk_keeps_the_rest(path):
    save_disk(path, "NEW-1")
    assert path.read_text() == EXAMPLE.replace("1234-ABCD", "NEW-1")


def test_save_disk_creates_the_file(tmp_path):
    path = tmp_path / "new" / "config.toml"
    save_disk(path, "NEW-1")
    config = load_config(path)
    assert (config.disk_uuid, config.disk_folder, config.profiles) == ("NEW-1", "Drive", {})
