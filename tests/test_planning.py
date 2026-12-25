from fake_drive import DANGLING, FakeDrive, Node, doc, file, folder, form, shortcut

from drivecopy.names import suffixed
from drivecopy.planning import Plan, Target, build_plan
from drivecopy.rclone import MY_DRIVE_FS, SHARED_FS


def plan_of(*nodes: Node) -> Plan:
    return build_plan(FakeDrive(nodes), [Target(MY_DRIVE_FS, "Mi unidad")])


def paths(plan: Plan) -> list[str]:
    return sorted(planned.path for planned in plan.files)


def test_plain_tree_is_one_job():
    plan = plan_of(folder("A", "a", file("x.txt", "1", "hola")), doc("Nota", "2"))
    assert paths(plan) == ["Mi unidad/A/x.txt", "Mi unidad/Nota.docx"]
    assert len(plan.trees) == 1
    assert (plan.singles, plan.skipped, plan.renamed) == ([], [], [])
    sizes = {planned.path: planned.size for planned in plan.files}
    assert sizes == {"Mi unidad/A/x.txt": 4, "Mi unidad/Nota.docx": -1}


def test_duplicate_folders_become_separate_jobs():
    plan = plan_of(
        folder("Fotos", "f1", file("a.jpg", "1")),
        folder("Fotos", "f2", file("a.jpg", "2")),
        file("suelto.txt", "3"),
    )
    first, second = suffixed("Fotos", "f1", True), suffixed("Fotos", "f2", True)
    assert paths(plan) == sorted(
        [f"Mi unidad/{first}/a.jpg", f"Mi unidad/{second}/a.jpg", "Mi unidad/suelto.txt"]
    )
    assert plan.singles == []
    assert sorted(plan.renamed) == [f"Mi unidad/{name}" for name in sorted([first, second])]


def test_nested_duplicates():
    plan = plan_of(
        folder(
            "Fotos", "f1", folder("Sub", "s1", file("a", "1")), folder("sub", "s2", file("a", "2"))
        ),
        folder("Fotos", "f2", file("b", "3")),
    )
    outer = f"Mi unidad/{suffixed('Fotos', 'f1', True)}"
    assert f"{outer}/{suffixed('Sub', 's1', True)}/a" in paths(plan)
    assert f"{outer}/{suffixed('sub', 's2', True)}/a" in paths(plan)
    assert len(plan.files) == 3


def test_duplicates_below_a_plain_folder():
    plan = plan_of(
        folder("A", "a", folder("B", "b1", file("x", "1")), folder("B", "b2", file("x", "2")))
    )
    assert f"Mi unidad/A/{suffixed('B', 'b1', True)}/x" in paths(plan)
    assert len(plan.files) == 2


def test_colliding_files_are_excluded_literally():
    plan = plan_of(file("a[1].txt", "1"), file("A[1].txt", "2"), file("a1.txt", "3"))
    [tree] = plan.trees
    assert sorted(tree.excludes) == [r"/A\[1\].txt", r"/a\[1\].txt"]
    assert sorted(job.file.id for job in plan.singles) == ["1", "2"]
    assert paths(plan) == sorted(
        f"Mi unidad/{name}"
        for name in ["a1.txt", suffixed("a[1].txt", "1", False), suffixed("A[1].txt", "2", False)]
    )


def test_exported_document_collides_with_a_real_file():
    plan = plan_of(doc("Nota", "1"), file("Nota.docx", "2"))
    assert sorted(job.file.id for job in plan.singles) == ["1", "2"]


def test_forms_are_skipped_not_lost():
    plan = plan_of(folder("A", "a", form("Encuesta", "1")), file("x", "2"))
    [skipped] = plan.skipped
    assert skipped.path == "Mi unidad/A/Encuesta"
    assert "no se puede exportar" in skipped.reason
    assert paths(plan) == ["Mi unidad/x"]


def test_dangling_shortcut_is_skipped():
    plan = plan_of(Node("roto", "1", DANGLING), file("x", "2"))
    [skipped] = plan.skipped
    assert "acceso directo roto" in skipped.reason
    assert paths(plan) == ["Mi unidad/x"]


def test_shortcut_cycle_across_jobs_ends():
    """Each folder is listed on its own here, so rclone cannot see the cycle."""
    a = folder("A", "a", folder("X", "x", file("f", "1")))
    b = folder("B", "b", folder("Y", "y", file("g", "2")))
    a.children.append(shortcut("X", "s1", b))
    b.children.append(shortcut("Y", "s2", a))

    plan = build_plan(FakeDrive([a], shared=[b]), [Target(MY_DRIVE_FS, "Mi unidad")])

    x, to_b = suffixed("X", "x", True), suffixed("X", "b\ts1", True)
    assert paths(plan) == sorted(
        [f"Mi unidad/A/{x}/f", f"Mi unidad/A/{to_b}/{suffixed('Y', 'y', True)}/g"]
    )
    [skipped] = plan.skipped
    assert "circular" in skipped.reason


def test_folder_and_its_shortcut_both_keep_their_contents():
    """A recursive listing shows one of the two as empty."""
    photos = folder("Fotos", "f", file("a", "1"), folder("Sub", "s", file("b", "2")))
    album = folder("Álbum", "al", shortcut("Mis fotos", "sc", photos))
    for nodes in ([album, photos], [photos, album]):
        plan = plan_of(*nodes)
        assert paths(plan) == [
            "Mi unidad/Fotos/Sub/b",
            "Mi unidad/Fotos/a",
            "Mi unidad/Álbum/Mis fotos/Sub/b",
            "Mi unidad/Álbum/Mis fotos/a",
        ]
        assert plan.renamed == []


def test_shortcut_to_a_folder_above_the_job_is_circular():
    """X is listed on its own, so rclone does not know that A is above it."""
    a = folder("A", "a")
    x = folder("X", "x", file("f", "1"), shortcut("Arriba", "s", a))
    a.children += [x, folder("x", "x2", file("g", "2"))]
    plan = plan_of(a)
    assert sorted(planned.id for planned in plan.files) == ["1", "2"]
    [skipped] = plan.skipped
    assert "circular" in skipped.reason


def test_two_targets():
    drive = FakeDrive([file("x", "1")], [file("y", "2")])
    plan = build_plan(
        drive, [Target(MY_DRIVE_FS, "Mi unidad"), Target(SHARED_FS, "Compartido conmigo")]
    )
    assert paths(plan) == ["Compartido conmigo/y", "Mi unidad/x"]
