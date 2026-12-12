"""Failures before publication must leave an intact previous file."""
import errno
import os
import subprocess
import sys

import pytest

from echomemo.atomic import replacement
from echomemo.vectors import save_json


def test_vector_json_flush_failure_preserves_previous_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    save_json(path, {"enabled": False})
    original = path.read_bytes()

    def full(_fd):
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError, match="disk full"):
        save_json(path, {"enabled": True})
    assert path.read_bytes() == original and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("stage", ["flush", "conflict", "busy"])
def test_failed_replacement_preserves_destination_and_removes_staging(tmp_path, monkeypatch, stage):
    path = tmp_path / "settings.toml"
    path.write_bytes(b"original")

    def full(_fd):
        raise OSError(errno.ENOSPC, "disk full")

    def busy(*_args):
        raise PermissionError("busy")

    if stage == "flush":
        monkeypatch.setattr(os, "fsync", full)
    if stage == "busy":
        monkeypatch.setattr(os, "replace", busy)
    with pytest.raises(OSError, match={"flush": "disk full", "conflict": "changed", "busy": "busy"}[stage]):
        with replacement(path, b"new") as pending:
            assert pending.read_bytes() == b"new"
            if stage == "conflict":
                path.write_bytes(b"external")
                raise OSError("changed")
    assert path.read_bytes() == (b"external" if stage == "conflict" else b"original")
    assert list(tmp_path.iterdir()) == [path]


def test_process_exit_before_replace_keeps_previous_file_and_allows_retry(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_bytes(b"original")
    child = subprocess.run([sys.executable, "-c", """
import os, sys
from pathlib import Path
from echomemo.atomic import replacement
with replacement(Path(sys.argv[1]), b"interrupted"):
    os._exit(17)
""", str(path)])
    assert child.returncode == 17
    assert path.read_bytes() == b"original"
    with replacement(path, b"retry"):
        pass
    assert path.read_bytes() == b"retry"
