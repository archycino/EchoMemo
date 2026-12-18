"""Remove only the selected library's managed files, never the notes vault."""
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import mkdtemp

from .config import profile_config_path
from .errors import WriteError
from .panel_actions import Target
from .recovery import library_lock, readonly_library_database, verify_recovery_schema
from .recall_state import directory as vector_directory
from .roles import checked_settings
from .share_scope import pairing_key
from .share_store import ShareStore


class DeleteRole(Target):
    name: str


def _check_recovery(data):
    # Restoring keeps the archived bytes. Only known, unchanged restored copies are disposable.
    trash = data / "trash"
    if trash.is_symlink() or trash.is_junction():
        raise WriteError("conflict", "回收站是链接，请先检查。")
    try:
        with readonly_library_database(data / "index.sqlite") as db:
            verify_recovery_schema(db)
            if db.execute("SELECT 1 FROM mutation_log WHERE state='prepared' LIMIT 1").fetchone():
                raise WriteError("conflict", "还有未完成的写入，请先打开角色完成恢复。")
            rows = db.execute("SELECT entry_id, metadata, restored_by FROM trash_entries").fetchall()
        count = sum(restored is None for _, _, restored in rows)
        if count:
            raise WriteError("conflict", f"回收站还有 {count} 篇。请先恢复并备份角色，再删除整个角色。")
        known = {key + ".md": json.loads(meta)["content_hash"] for key, meta, _ in rows}
        if trash.exists():
            for file in trash.iterdir():
                if (file.name not in known or file.is_symlink() or not file.is_file()
                        or sha256(file.read_bytes()).hexdigest() != known[file.name]):
                    raise WriteError("conflict", "回收站有无法核对的文件，请先检查并备份。")
    except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        raise WriteError("conflict", "无法核对恢复记录，请先修复并备份角色。") from exc


def _remove_vectors(folder):
    # A builder can still hold update.lock on Windows. Remove credentials first.
    # Leave unfamiliar files alone and report the directory if it cannot be emptied.
    if not folder.exists():
        return
    if folder.resolve() != folder.absolute():
        raise OSError("Vector directory changed")
    (folder / "settings.json").unlink(missing_ok=True)
    for file in folder.iterdir():
        if re.fullmatch(r"[0-9a-f]{32}\.json", file.name):
            file.unlink(missing_ok=True)
    (folder / "update.lock").unlink(missing_ok=True)
    folder.rmdir()


def delete_role(routes, edit):
    slot = routes.get(edit.library)
    if not slot:
        raise WriteError("conflict", "角色已变化，请刷新。")
    with slot.lock:
        try:
            config, _, fingerprint = checked_settings(slot.config, edit.library, slot.module_path)
            root = config.path.parent
            home = root.parent.parent
            if (fingerprint != edit.fingerprint or edit.name != config.persona.self_name
                    or config.path != profile_config_path(home, config.environment, config.profile)):
                raise WriteError("conflict", "请核对角色名、角色目录和当前配置。")
            if slot.service:
                slot.service.close()
                slot.service = None
            with library_lock(config.memory.memory_dir, existing=True):
                current, _, stamp = checked_settings(config, edit.library, slot.module_path)
                if stamp != fingerprint or current.persona.self_name != edit.name:
                    raise WriteError("conflict", "角色设置已变化，请刷新。")
                _check_recovery(config.data_dir)
                vectors = vector_directory(config, edit.library)
                vault = config.memory.vault_dir
                if vectors.resolve() != vectors.absolute() or (vault and vault.is_relative_to(vectors)):
                    raise WriteError("invalid_role", "向量目录经过链接或包含笔记库，请先核对位置。")
                # Keep unrelated files and any separate notes vault in place.
                files = [config.path, root / ".echomemo-initialized", config.memory.memory_dir, config.data_dir]
                modules = root / "modules.toml"
                if modules.is_file():
                    files.append(modules)
                if any(path.parent != root or path.is_symlink() or path.is_junction()
                       or (config.memory.vault_dir and config.memory.vault_dir.is_relative_to(path))
                       for path in files):
                    raise WriteError("invalid_role", "目录包含链接或笔记库，无法安全删除。")
                staged = Path(mkdtemp(prefix=".removing-", dir=root.parent))
                moved = []
                try:
                    for path in files:
                        path.rename(staged / path.name)
                        moved.append(path)
                    with routes.removing(edit.library):
                        if config.environment == "profiles":
                            ShareStore(home).forget_library(pairing_key(config, edit.library))
                except Exception:
                    for path in reversed(moved):
                        (staged / path.name).rename(path)
                    staged.rmdir()
                    raise
                slot.retired = True
            warnings = []
            for folder, remove in ((vectors, _remove_vectors), (staged, shutil.rmtree)):
                try:
                    remove(folder)
                except FileNotFoundError:
                    pass
                except OSError:
                    warnings.append(f"角色已移除，请手动清理残留文件（可能含密钥或原文）：{folder}")
            try:
                (root / ".echomemo.lock").unlink(missing_ok=True)
                if not any(root.iterdir()):
                    root.rmdir()
            except OSError:
                warnings.append(f"角色已移除，请检查残留目录：{root}")
            return {"warning": " ".join(warnings)}
        except (OSError, ValueError) as error:
            raise WriteError("delete_failed", f"无法完成删除，请检查文件占用和角色目录。{error}") from error
