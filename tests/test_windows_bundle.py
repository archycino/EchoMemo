"""Exercise the bundle builder without downloading CPython or installing packages."""

import io
from pathlib import Path
import runpy
import tarfile
import zipfile

import pytest


builder = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/build_windows_bundle.py"))


def test_python_archive_uses_system_vc_runtime(tmp_path):
    archive = tmp_path / "python.tar.gz"
    with tarfile.open(archive, "w:gz") as package:
        for name in ("python.exe", "VCRUNTIME140.dll", "vcruntime140_1.dll", "DLLs/sqlite3.dll"):
            entry = tarfile.TarInfo("python/" + name)
            entry.mtime = 1_700_000_000  # ZIP timestamps start in 1980.
            entry.size = 1
            package.addfile(entry, io.BytesIO(b"x"))

    bundle = tmp_path / "bundle"
    runtime = bundle / "app"
    builder["extract_python"](archive, runtime)
    assert {p.name for p in runtime.iterdir()} == {"python.exe", "DLLs"}
    builder["copy_source"](Path("LICENSE"), bundle)
    result = tmp_path / "preview.zip"
    builder["write_bundle"](bundle, runtime, result)
    with zipfile.ZipFile(result) as package:
        assert set(package.namelist()) == {"app/python.exe", "app/DLLs/sqlite3.dll", "LICENSE"}
        assert b"Copyright (c) 2026 ArchyCino" in package.read("LICENSE")


@pytest.mark.parametrize("name", ["VCRUNTIME140_1.DLL", "msvcp140.dll", "vc_redist.x64.exe"])
def test_dependency_cannot_reintroduce_vc_runtime(tmp_path, name):
    bundle = tmp_path / "bundle"
    runtime = bundle / "app"
    dependency = runtime / "Lib" / "site-packages" / "dependency"
    dependency.mkdir(parents=True)
    (dependency / name).touch()
    with pytest.raises(ValueError, match="Do not bundle"):
        builder["write_bundle"](bundle, runtime, tmp_path / "preview.zip")
