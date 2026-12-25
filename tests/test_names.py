from drivecopy.names import collision_key, glob_escape, local_names, suffixed


def test_only_colliding_names_get_a_suffix():
    names = local_names([("Foto.jpg", "1", False), ("foto.jpg", "2", False), ("x.jpg", "3", False)])
    assert names == ["Foto (356a192b).jpg", "foto (da4b9237).jpg", "x.jpg"]


def test_folder_suffix_ignores_dots():
    assert suffixed("v1.2", "1", True) == "v1.2 (356a192b)"


def test_dotfile_keeps_its_whole_name():
    assert suffixed(".env", "1", False) == ".env (356a192b)"


def test_file_and_folder_can_collide():
    assert local_names([("A", "1", True), ("a", "2", False)]) == ["A (356a192b)", "a (da4b9237)"]


def test_unicode_forms_collide():
    assert collision_key("José") == collision_key("JOSÉ")


def test_glob_escape():
    assert glob_escape("b[1]{x}*?\\") == r"b\[1\]\{x\}\*\?" + "\\\\"


def test_glob_escape_survives_filter_files():
    assert glob_escape("a\nb ") == "a?b?"
