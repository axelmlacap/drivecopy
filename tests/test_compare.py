from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fake_drive import WHEN

from drivecopy.compare import compare
from drivecopy.planning import PlannedFile
from drivecopy.rclone import Entry


def planned(path="A/x", size=3, md5="aa"):
    return PlannedFile(path, "1", size, WHEN, md5)


def on_disk(path="A/x", size=3, md5=None, late=0.0, is_dir=False):
    return Entry(path, path, "", is_dir, size, WHEN + timedelta(seconds=late), md5=md5)


@pytest.mark.parametrize(
    ("file", "local", "bucket"),
    [
        (planned(), [], "missing"),
        (planned(), [on_disk(is_dir=True)], "missing"),
        (planned(), [on_disk()], "ok"),
        (planned(), [on_disk(late=1.9)], "ok"),
        (planned(), [on_disk(late=2.5)], "different"),
        (planned(), [on_disk(size=4)], "different"),
        (planned("a/José"), [on_disk("A/José")], "ok"),
        (planned(size=-1, md5=None), [on_disk(size=900)], "ok"),
        (planned(size=-1, md5=None), [on_disk(size=900, late=60)], "different"),
    ],
)
def test_compare_by_size_and_time(file, local, bucket):
    result = compare([file], local)
    assert {name for name in ("ok", "missing", "different") if getattr(result, name)} == {bucket}


@pytest.mark.parametrize(
    ("in_drive", "stored"),
    [
        (datetime(1970, 1, 1, tzinfo=UTC), datetime(1980, 1, 1, tzinfo=UTC)),
        (datetime(2150, 1, 1, tzinfo=UTC), datetime(2107, 12, 31, 23, 59, 59, tzinfo=UTC)),
    ],
)
def test_dates_exfat_cannot_store(in_drive, stored):
    file = replace(planned(), mod_time=in_drive)
    assert compare([file], [replace(on_disk(), mod_time=stored)]).ok == [file]


@pytest.mark.parametrize(
    ("file", "local", "bucket"),
    [
        (planned(), [], "missing"),
        (planned(), [on_disk(md5="aa", late=60)], "ok"),
        (planned(), [on_disk(md5="bb")], "different"),
        (planned(), [on_disk(size=4, md5="aa")], "different"),
        (planned(size=-1, md5=None), [on_disk(size=900, md5="zz", late=60)], "existence_only"),
    ],
)
def test_compare_by_hash(file, local, bucket):
    result = compare([file], local, hashes=True)
    buckets = ("ok", "missing", "different", "existence_only")
    assert {name for name in buckets if getattr(result, name)} == {bucket}
