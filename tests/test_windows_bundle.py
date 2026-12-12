"""Exercise the bundle builder without downloading CPython or installing packages."""

import io
from pathlib import Path
import runpy
import tarfile
import tomllib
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


def test_only_public_example_files_and_built_assets_are_staged(tmp_path):
    root = builder["ROOT"]
    (tmp_path / "MANIFEST.in").write_bytes((root / "MANIFEST.in").read_bytes())
    package = tmp_path / "src/echomemo"
    for name in ("examples/mine/settings.toml", "examples/mine/Memory/private.md",
                 "examples/shawujing/Memory/02_Notes/draft.md", "examples/shawujing/Vault/personal.md",
                 "src/echomemo/local/test.py", "src/echomemo/static/private.md",
                 "src/echomemo/static/assets/session.json", "src/echomemo/static/assets/draft.js",
                 "src/echomemo/static/assets/index-abc123_4.js", "src/echomemo/cli.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    patterns = tomllib.loads((root / "pyproject.toml").read_text("utf8"))["tool"]["setuptools"]["package-data"]
    sources = builder["package_sources"](package, patterns["echomemo"])
    assert sources == {Path("cli.py"), Path("static/assets/index-abc123_4.js")}
    demo = root / "examples/shawujing"
    for path in demo.rglob("*"):
        if path.is_file():
            target = tmp_path / path.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch()
    samples = builder["public_examples"](tmp_path)
    assert len(samples) == 69 and "examples/shawujing/settings.toml" in samples
    assert all((root / name).is_file() and name.startswith("examples/shawujing/") for name in samples)
    (tmp_path / "examples/shawujing/settings.toml").unlink()
    with pytest.raises(ValueError, match="settings.toml"):
        builder["public_examples"](tmp_path)


@pytest.mark.parametrize("name", [
    "config.toml", "nested/CONFIG.TOML", "app/.data/file", "app/private/Memory/note.md",
    "app/Vault/reference.md", "examples/another/settings.toml", "examples/shawujing/Memory/extra.md",
    "app/.echomemo-backups/draft.md", "deployment/default.json", "logs/engine.log.1", "events.jsonl",
    "local.sqlite", "local.sqlite3-wal", "local.DB", "local.db-journal", "app/.env.local",
])
def test_bundle_rejects_private_entries(tmp_path, name):
    bundle = tmp_path / "bundle"
    path = bundle / name
    path.parent.mkdir(parents=True)
    path.touch()
    with pytest.raises(ValueError, match="Unexpected release file"):
        builder["write_bundle"](bundle, bundle / "app", tmp_path / "preview.zip")


def test_bundle_allows_sqlite_license_and_public_sample(tmp_path):
    bundle = tmp_path / "bundle"
    public = builder["public_examples"](builder["ROOT"])
    names = {"third_party/python/LICENSE.sqlite.txt", "app/DLLs/sqlite3.dll",
             "app/share/echomemo/config.example.toml", "deployment/current.txt", *public}
    for name in names:
        path = bundle / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    result = tmp_path / "preview.zip"
    builder["write_bundle"](bundle, bundle / "app", result, public)
    with zipfile.ZipFile(result) as archive:
        assert set(archive.namelist()) == names
