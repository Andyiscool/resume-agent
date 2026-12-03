"""Runs last: the suite must not have created, changed or removed anything in data/."""
from conftest import DATA_SNAPSHOT, snapshot_data_dir


def test_data_dir_untouched():
    assert snapshot_data_dir() == DATA_SNAPSHOT
