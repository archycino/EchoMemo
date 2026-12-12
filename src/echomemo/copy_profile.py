"""Copy a stopped role to a new location without weakening normal ownership checks."""

import argparse
from contextlib import closing
import os.path
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import tomllib
from uuid import uuid4

import tomlkit

from .config import Config, load_config, validate_config_location
from .errors import IndexErrorState
from .recovery import (
    LibraryStateError, _local_paths, _write_library_marker, library_lock,
    verify_database_identity, verify_index_format, verify_recovery_schema,
)


def _copy_database(config: Config, destination: Path, library_id: str) -> None:
    # SQLite backup includes committed WAL pages. Never copy the sidecars separately.
    source = config.data_dir / "index.sqlite"
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as old:
        old.execute("BEGIN")
        try:
            verify_database_identity(old, config.memory.memory_dir, source, config.role_key)
        except LibraryStateError as error:
            raise LibraryStateError(f"The source journal could not be verified: {error}") from error
        verify_index_format(old)
        verify_recovery_schema(old)
        with closing(sqlite3.connect(destination)) as new:
            old.backup(new)
            with new:
                new.execute(
                    "INSERT INTO meta_state VALUES ('library_id', ?), ('memory_root', 'Memory'), ('role', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (library_id, config.role_key),
                )
            if new.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise LibraryStateError("Copied database failed integrity_check")


def _replace_memory_path(contents: str, settings: dict, key: str, value: str) -> str:
    old = settings["memory"][key]
    if old == value:
        return contents
    settings["memory"][key] = value
    document = tomlkit.parse(contents)
    document["memory"][key] = value
    changed = tomlkit.dumps(document)
    if tomllib.loads(changed, parse_float=str) != settings:
        raise ValueError(f"Could not update memory.{key} in the copied configuration")
    return changed


def _rebase_config(path: Path, source: Config, target: Path) -> None:
    original = contents = path.read_bytes().decode("utf-8")
    settings = tomllib.loads(contents, parse_float=str)
    if (vault := source.memory.vault_dir) is not None:
        if vault.is_relative_to(source.path.parent):
            rebased = vault.relative_to(source.path.parent)
        else:
            try:
                rebased = Path(os.path.relpath(vault, target))
            except ValueError:  # Windows 上不同盘符之间无法用相对路径表达。
                rebased = vault
        contents = _replace_memory_path(contents, settings, "vault_dir", rebased.as_posix())
    if contents != original:
        path.write_bytes(contents.encode("utf-8"))


def copy_profile(config_path: Path, destination: Path) -> Path:
    """Publish only a complete copy. Stop clients and external editors before calling."""
    config = load_config(config_path, use_environment=False)
    source = config.path.parent
    target = validate_config_location(destination / "config.toml").parent
    if target.exists() or target.is_relative_to(source):
        raise ValueError("Choose a new directory outside the source role")
    vault = config.memory.vault_dir
    root = config.memory.memory_dir
    database, _ = _local_paths(root, config.data_dir / "index.sqlite")
    if not root.is_dir() or not database.is_file():
        raise LibraryStateError("Open and verify the source role before copying it")

    def skip(directory: str, names: list[str]) -> set[str]:
        parent = Path(directory)
        for name in names:
            item = parent / name
            if item.is_symlink() or item.is_junction():
                raise ValueError(f"Cannot copy a linked role entry: {item}")
        if parent == source:
            return {".echomemo.lock", ".echomemo-initialized"}
        if parent == config.data_dir:
            return {"index.sqlite", "index.sqlite-wal", "index.sqlite-shm", "index.sqlite-journal",
                    "boot.json"} | {name for name in names if name.startswith("reading-paths.sqlite")}
        return set()

    target.parent.mkdir(parents=True, exist_ok=True)
    with library_lock(root), TemporaryDirectory(dir=target.parent) as temporary:
        # 与目标同级，复制后的相对外部笔记路径可在发布前直接核验。
        staged = Path(temporary)
        shutil.copytree(source, staged, ignore=skip, dirs_exist_ok=True)
        _rebase_config(staged / "config.toml", config, target)
        copied = load_config(staged / "config.toml", use_environment=False)
        expected = staged / vault.relative_to(source) if vault and vault.is_relative_to(source) else vault
        if copied.memory.vault_dir != expected:
            raise ValueError("The copied configuration resolves to a different notes directory")
        library_id = uuid4().hex
        _copy_database(config, copied.data_dir / database.name, library_id)
        _write_library_marker(staged / ".echomemo-initialized", library_id)
        if target.exists():
            raise FileExistsError(target)
        staged.rename(target)
    return target / "config.toml"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("destination", type=Path, help="new, absent role directory")
    args = parser.parse_args()
    try:
        print(copy_profile(args.config, args.destination))
    except (IndexErrorState, OSError, ValueError, sqlite3.Error, TimeoutError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
