"""Record workbench membership once, independently of the host's MCP selection."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3

from .atomic import replacement
from .config import CONFIG_NAME, ROLE_LIST, Config, ConfigError, load_config
from .errors import IndexErrorState
from .modules import load_modules
from .recovery import existing_library_id, file_lock


def existing_role(path: Path) -> tuple[Config, str]:
    """An attachment must already have its own complete, consistent library."""
    if not path.is_absolute() or path.drive.startswith("\\\\"):
        raise ConfigError("请填写本机角色文件夹或 config.toml 的绝对路径。")
    config = load_config(path / CONFIG_NAME if path.is_dir() else path)
    load_modules(config)
    return config, existing_library_id(config.memory.memory_dir, config.role_key)


def _installed_configs(home: Path):
    """Visit grouping directories once. A role is a leaf, including while uninitialized."""
    pending = [home]
    while pending:
        folder = pending.pop()
        children = []
        config = marker = memory = False
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    name = os.path.normcase(entry.name)
                    config |= name == CONFIG_NAME
                    marker |= name == ".echomemo-initialized"
                    memory |= name == os.path.normcase("Memory")
                    if (entry.is_dir(follow_symlinks=False) and not entry.is_junction()
                            and not entry.name.startswith((".import-", ".removing-"))):
                        children.append(Path(entry.path))
        except OSError:
            continue
        if config:
            if marker:
                yield folder / CONFIG_NAME
                continue
            if memory:
                continue
        pending.extend(sorted(children, reverse=True))


class RoleRegistry:
    def __init__(self, home: Path):
        self.home = home
        self.path = home / ROLE_LIST
        self.lock = self.path.with_suffix(".lock")

    def read(self) -> dict[str, Path]:
        if self.path.is_symlink() or self.path.is_junction():
            raise ConfigError("角色清单不能是链接。")
        try:
            records = json.loads(self.path.read_bytes())
            if not isinstance(records, dict):
                raise ValueError
            result = {}
            for library, item in records.items():
                if not re.fullmatch("[0-9a-f]{32}", library) or not isinstance(item, str):
                    raise ValueError
                path = Path(item)
                if (os.path.normcase(path.name) != CONFIG_NAME or ".." in path.parts or path.drive.startswith("\\\\")
                        or (path.anchor and not path.is_absolute())):
                    raise ValueError
                result[library] = self.home / path
            return result
        except FileNotFoundError:
            return {}
        except ValueError as error:
            raise ConfigError(f"请检查或恢复工作台角色清单 {self.path}。") from error

    def _write(self, entries: dict[str, Path]):
        stored = {key: (p.relative_to(self.home) if p.is_relative_to(self.home) else p).as_posix()
                  for key, p in entries.items()}
        raw = json.dumps(stored, ensure_ascii=False, indent=2) + "\n"
        with replacement(self.path, raw.encode("utf-8")):
            pass

    def install(self, selected: dict[str, Path]):
        """Always prefer explicitly selected paths over copies with the same ID."""
        with file_lock(self.lock):
            if self.path.exists():
                entries = self.read()
                # bind has verified a deliberate replacement of the default library.
                retained = {k: p for k, p in entries.items() if p not in selected.values() or k in selected}
                updated = self._updated(retained, selected)
                if updated != entries:
                    self._write(updated)
                return
            entries = selected.copy()
            for path in _installed_configs(self.home):
                if path in selected.values():
                    continue
                try:
                    config, identity = existing_role(path)
                except (OSError, ValueError, IndexErrorState, sqlite3.Error):
                    continue  # Never repair or initialize an unknown folder.
                entries.setdefault(identity, config.path)
            self._write(entries)

    @staticmethod
    def _updated(entries: dict[str, Path], selected: dict[str, Path]) -> dict[str, Path]:
        for identity, path in selected.items():
            previous = entries.get(identity)
            if previous and previous != path and previous.exists():
                raise ConfigError("该库 ID 已登记在另一位置，请核对原库和副本。")
            if any(known == path and key != identity for key, known in entries.items()):
                raise ConfigError("该路径已登记其他库 ID，请先核对原库及备份。")
        return entries | selected

    @contextmanager
    def changing(self, identity: str, path: Path | None):
        """Keep the registry lock until role publication or grant removal has succeeded."""
        with file_lock(self.lock):
            entries = self.read()
            if path is None:
                updated = {key: item for key, item in entries.items() if key != identity}
            else:
                updated = self._updated(entries, {identity: path})
            if updated == entries:
                yield
                return
            self._write(updated)
            try:
                yield
            except BaseException:
                self._write(entries)
                raise
