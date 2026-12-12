"""Build a new role from visible Markdown files in an external directory."""

from contextlib import suppress
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory

from .config import (
    DEFAULT_DETAIL_FOLDER, EXAMPLE_PROFILE, TOPIC_FOLDER, ServerConfig, is_valid_path_component, load_config,
    profile_config_path, validate_config_location,
)
from .installer import InstallError, create_profile
from .modules import load_modules
from .rebuild_text import rebuild_text


_LOOSE_NOTES = "02_Notes"


def _issue(relative, code, detail):
    return dict(rel_path=relative.as_posix(), code=code, detail=str(detail))


def _regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _source_files(root, issues):
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            if directory.resolve(strict=True) != directory:
                issues.append(_issue(directory.relative_to(root), "linked_path", "跳过链接目录。"))
                continue
            # A role wrapper would turn Memory/00_Topics into ordinary details.
            # Never combine multiple roles just because their parent was selected.
            memory = directory / "Memory"
            if (not memory.is_symlink() and not memory.is_junction() and memory.is_dir()
                    and ((directory / "config.toml").is_file()
                         or (directory / ".echomemo-initialized").exists()
                         or (memory / TOPIC_FOLDER).is_dir())):
                raise InstallError(f"检测到角色目录。请单独选择其 Markdown 原文目录 {memory}。")
            paths = sorted(directory.iterdir())
        except (OSError, RuntimeError) as error:
            if directory == root:
                raise InstallError(f"无法打开导入源目录 {root}。") from error
            issues.append(_issue(directory.relative_to(root), "unreadable_path", error))
            continue
        for path in paths:
            relative = path.relative_to(root)
            try:
                info = path.lstat()
                if path.name.startswith(".") or (
                        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN):
                    issues.append(_issue(relative, "hidden_path", "跳过隐藏文件或目录。"))
                elif stat.S_ISLNK(info.st_mode) or path.is_junction():
                    issues.append(_issue(relative, "linked_path", "跳过链接文件或目录。"))
                elif stat.S_ISDIR(info.st_mode) or path.suffix.lower() == ".md":
                    if not is_valid_path_component(path.name):
                        issues.append(_issue(relative, "invalid_path", "路径名称无效。"))
                    elif stat.S_ISDIR(info.st_mode):
                        pending.append(path)
                    elif not _regular(info):
                        issues.append(_issue(relative, "linked_path" if stat.S_ISREG(info.st_mode) else "invalid_path",
                                             "仅导入没有其他硬链接的普通 Markdown 文件。"))
                    else:
                        yield relative
            except OSError as error:
                issues.append(_issue(relative, "unreadable_path", error))


def _revision(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _read_file(source):
    info = source.lstat()
    if not _regular(info) or source.resolve(strict=True) != source:
        raise InstallError("源路径已经改变或指向链接。")
    with source.open("rb") as original:
        before = os.fstat(original.fileno())
        if not _regular(before) or _revision(before) != _revision(info):
            raise InstallError("源文件在导入期间已变化。")
        raw = original.read()
        if (_revision(info) != _revision(os.fstat(original.fileno()))
                or _revision(info) != _revision(source.lstat())):
            raise InstallError("源文件在导入期间已变化。")
    return raw, info


def _copy_markdown(source, memory, issues):
    # Explicit relative paths take precedence over loose notes routed into 02_Notes.
    paths = sorted(_source_files(source, issues), key=lambda path: (len(path.parts) == 1, path.as_posix()))
    for folder in (TOPIC_FOLDER, DEFAULT_DETAIL_FOLDER):
        (memory / folder).rmdir()
    occupied = {}
    copied = 0
    for relative in paths:
        loose_folder, _ = occupied.get(_LOOSE_NOTES.casefold(), (_LOOSE_NOTES, False))
        destination = relative if len(relative.parts) > 1 else Path(loose_folder) / relative
        parents = [parent.as_posix() for parent in destination.parents if parent != Path(".")]
        entries = {name.casefold(): (name, False) for name in parents}
        name = destination.as_posix()
        entries[name.casefold()] = (name, True)
        conflict = next((occupied[key][0] for key, entry in entries.items()
                         if key in occupied and (entry[1] or entry != occupied[key])), None)
        if conflict is not None:
            issues.append(_issue(relative, "path_conflict", f"目标路径 {name} 与 {conflict} 冲突。"))
            continue
        try:
            raw, info = _read_file(source / relative)
        except (InstallError, OSError, RuntimeError) as error:
            issues.append(_issue(relative, "unreadable_path", error))
            continue
        target = memory / destination
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(raw)
        os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
        occupied.update(entries)
        copied += 1
    for folder in (TOPIC_FOLDER, DEFAULT_DETAIL_FOLDER):
        if folder.casefold() not in occupied:
            (memory / folder).mkdir(exist_ok=True)
    return copied


def _publish(staged, target):
    try:
        target.mkdir()
    except FileExistsError as error:
        raise InstallError(f"角色目录已存在 {target}。") from error
    try:
        # Make the configuration visible only when Memory and its index are in place.
        for entry in sorted(staged.iterdir(), key=lambda item: item.name == "config.toml"):
            destination = target / entry.name
            if destination.exists() or destination.is_symlink() or destination.is_junction():
                raise FileExistsError(destination)
            entry.rename(destination)
    except OSError as error:
        with suppress(OSError):
            target.rmdir()
        raise InstallError(f"导入未发布。如果 {target} 中已有导入文件，请先移走后重试。") from error


def import_text(source: Path, home: Path, environment: str, profile: str, *, name=None, user_label=None,
                server: ServerConfig | None = None, example: Path | None = None) -> dict:
    """Copy Markdown into a fresh role and index it without opening source state."""
    source = Path(os.path.abspath(source))
    if not source.is_dir() or source.is_symlink() or source.is_junction() or source.resolve() != source:
        raise InstallError(f"请选择不经过链接的 Markdown 源目录 {source}。")
    target = validate_config_location(profile_config_path(home, environment, profile)).parent
    if target.exists() or target.is_symlink() or target.is_junction():
        raise InstallError(f"角色目录已存在 {target}。")
    if target.is_relative_to(source):
        raise InstallError(f"目标角色必须在源目录 {source} 之外。")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent, prefix=".import-") as work:
        staged = create_profile(Path(work), environment, profile, name=name, user_label=user_label, server=server)
        if example is not None:
            _stage_example(example, staged)
        config = load_config(staged, use_environment=False)
        issues = []
        copied = _copy_markdown(source, config.memory.memory_dir, issues)
        if not copied:
            reason = f"例如 {issues[0]['rel_path']}，{issues[0]['detail']}" if issues else ""
            raise InstallError(f"{source} 中没有可复制的 Markdown。{reason}")
        rebuilt = rebuild_text(config, load_modules(config))
        result = {key: rebuilt[key] for key in ("indexed", "topics", "mounts", "relations", "library_id", "issues")}
        result["issues"] = sorted(issues + result["issues"], key=lambda item: (item["rel_path"], item["code"]))
        if example is not None and (result["issues"] or result["indexed"] != copied):
            raise InstallError(f"示例记忆未能完整导入，请核对 {source}。")
        _publish(staged.parent, target)
    return dict(result, config=str(target / staged.name), copied=copied)


def _stage_example(sample: Path, staged: Path) -> None:
    issues = []
    vault = sample / "Vault"
    for relative in _source_files(vault, issues) if vault.exists() else ():
        raw, _ = _read_file(sample / "Vault" / relative)
        destination = staged.parent / "Vault" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as stream:
            stream.write(raw)
    if issues or (vault.exists() and not (staged.parent / "Vault").is_dir()):
        raise InstallError(f"示例参考资料不完整，请核对 {sample / 'Vault'}。")
    settings, _ = _read_file(sample / "settings.toml")
    with staged.open("ab") as stream:
        stream.write(b"\n" + settings)


def install_example(sample: Path, home: Path, server: ServerConfig) -> dict | None:
    """Install the distribution example in demo, outside personal sharing grants."""
    target = profile_config_path(home, "demo", sample.name).parent
    if target.exists() or target.is_symlink() or target.is_junction():
        return
    name = "沙悟净（示例）" if sample.name == EXAMPLE_PROFILE else sample.name
    return import_text(sample / "Memory", home, "demo", sample.name, name=name,
                       server=server, example=sample)
