"""Fixed launcher for the Windows distribution."""

import argparse
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from .atomic import replacement
from .config import Config, load_config, select_config_path, validate_config_location
from .errors import IndexErrorState, WriteError
from .recovery import existing_library_id, file_lock, library_lock, routing_library_id
from .role_registry import RoleRegistry, existing_role


_BIND_HINT = '请在解压目录打开 PowerShell，并运行 .\\EchoMemo.exe bind --config "<角色配置路径>" | Out-Host。'
_PANEL_HINT = ("请双击 EchoMemo.exe，或在解压目录的 PowerShell 中运行 "
               ".\\EchoMemo.exe panel start | Out-Host，然后在宿主重连。")


@dataclass(frozen=True)
class _Binding:
    config: Path
    library_id: str


def _default_file() -> Path:
    root = Path(os.environ.get("ECHOMEMO_BUNDLE_ROOT", ""))
    if not root.is_absolute():
        raise ValueError("请通过解压目录中的 EchoMemo.exe 启动。")
    return root / "deployment" / "default.json"


def _read_default(path: Path) -> _Binding | None:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        record = json.loads(data)
        config = Path(record["config"])
        library_id = record["library_id"]
        if (not isinstance(library_id, str) or not re.fullmatch(r"[0-9a-f]{32}", library_id)
                or (not config.is_absolute() and (config.anchor or ".." in config.parts))):
            raise ValueError
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"默认角色绑定文件无法读取。请核对或恢复 {path}。") from error
    return _Binding(path.parent.parent / config, library_id)


def _identity(config: Config, expected: str | None) -> str:
    library_id = existing_library_id(config.memory.memory_dir, config.role_key)
    if expected is not None and library_id != expected:
        raise ValueError(f"角色目录中的库与固定 ID 不符。请核对角色位置及原库备份。\n{config.path}")
    return library_id


def _bind(args: argparse.Namespace) -> int:
    from .indexer import Indexer
    from .modules import load_modules

    path = _default_file()
    config = load_config(args.config)
    modules = load_modules(config)
    home = config.home
    if args.home is not None:
        requested = Path(os.path.abspath(args.home))
        if requested not in config.path.parent.parents or (home is not None and requested != home):
            raise ValueError("请核对数据根目录与默认角色配置的位置。")
        home = requested
    root = config.memory.memory_dir
    if not root.is_dir():
        raise ValueError(f"角色的 Memory 目录不存在。\n{root}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_suffix(".lock")):
        previous = _read_default(path)
        if args.also_config and (previous or not home):
            raise ValueError("额外旧库仅在首次部署时指定。已部署后请在工作台中接入已有库。")
        selected = {}
        for old_path in args.also_config:
            old, old_id = existing_role(old_path.absolute())
            selected[old_id] = old.path
        if (previous is None and args.library_id is None and routing_library_id(root) is None
                and (not config.data_dir.exists() or not any(config.data_dir.iterdir()))):
            # Only the first explicit bind may initialize a fresh library.
            Indexer(config, modules)
        with library_lock(root):
            identity = _identity(config, args.library_id)
            if args.library_id is None and previous is not None and identity != previous.library_id:
                raise ValueError("更换默认记忆库时，请先核对角色，再使用 bind --config ... --library-id <目标库 ID>。"
                                 "可用 doctor --mcp-args --config ... 查询目标库 ID。")
            bundle = path.parent.parent
            if home is not None:
                if previous is None:
                    from .import_text import install_example

                    server = load_config(config.path, use_environment=False).server
                    for settings in sorted((bundle / "examples").glob("*/settings.toml")):
                        installed = install_example(settings.parent, home, server)
                        if installed:
                            selected[installed["library_id"]] = Path(installed["config"])
                selected[identity] = config.path
                RoleRegistry(home).install(selected)
            stored_config = config.path.relative_to(bundle) if config.path.is_relative_to(bundle) else config.path
            saved = {"config": stored_config.as_posix(), "library_id": identity}
            with replacement(path, (json.dumps(saved, ensure_ascii=False, indent=2) + "\n").encode("utf-8")):
                pass
    print(f"已绑定默认角色 {config.role_key}（{identity}）\n{config.path}")
    return 0


def _selection(args: argparse.Namespace) -> _Binding:
    options = (getattr(args, "home", None), getattr(args, "env", None), getattr(args, "profile", None))
    explicit = args.config is not None or any(value is not None for value in options)
    if explicit:
        home, environment, profile = options
        config = validate_config_location(select_config_path(args.config, home=home, environment=environment,
                                                             profile=profile))
        if args.library_id is not None:
            return _Binding(config, args.library_id)

    default = _read_default(_default_file())
    if explicit:
        if default is None or validate_config_location(default.config) != config:
            raise ValueError("为独立角色指定 --library-id。可用 doctor --mcp-args --config ... 查询。")
        return _Binding(config, default.library_id)
    if default is None:
        raise ValueError(f"尚未绑定默认角色。{_BIND_HINT}")
    if args.library_id is not None and args.library_id != default.library_id:
        raise ValueError("指定的 --library-id 与默认角色不符。请选择对应的 --config。")
    return default


def _startup_binding() -> tuple[Path, str] | None:
    try:
        default = _read_default(_default_file())
        if default is not None:
            return validate_config_location(default.config), default.library_id
    except (OSError, ValueError):
        pass
    return None


def _panel(args: argparse.Namespace) -> int:
    from . import windows_tray
    from .launcher import run_panel

    uses_default = args.config is None
    binding = _selection(args)
    args.config, args.library_id = binding.config, binding.library_id
    entry = windows_tray.bundle_entry() if args.action in {"start", "open", "restart"} else None
    # The startup shortcut always resolves the current distribution default.
    startup = (entry is not None
               and (uses_default
                    or _startup_binding() == (validate_config_location(binding.config), binding.library_id)))
    return run_panel(args, tray_entry=entry, startup=startup)


def _set_startup_shortcut(enabled: bool) -> bool:
    import subprocess
    from .windows_tray import bundle_entry

    entry = bundle_entry()
    if entry is None:
        raise ValueError("无法定位 Windows 安装入口。")
    try:
        result = subprocess.run(
            [str(entry), "startup", "on" if enabled else "off"], stdin=subprocess.DEVNULL,
            capture_output=True, check=False, encoding="utf-8", errors="replace", timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as error:
        raise OSError("修改登录启动设置超时。") from error
    if result.returncode:
        raise OSError(result.stderr.strip() or "无法修改登录启动设置。")
    state = json.loads(result.stdout)
    if not isinstance(state, dict) or type(state.get("enabled")) is not bool:
        raise ValueError("登录启动设置返回了无效状态。")
    return state["enabled"]


def _tray(argv: list[str]) -> int:
    from .launcher import _Launcher

    parser = argparse.ArgumentParser(prog="EchoMemo tray")
    parser.add_argument("action", choices=("status", "recover", "stop", "open", "startup-on", "startup-off"))
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--generation", required=True)
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{32}", args.generation):
        parser.error("invalid tray generation")
    try:
        launcher = _Launcher(args.config)
        if args.action in {"startup-on", "startup-off"}:
            with file_lock(_default_file().with_suffix(".lock")):
                result = launcher.tray_action(args.action, args.generation, default_binding=_startup_binding(),
                                              set_startup=lambda: _set_startup_shortcut(args.action == "startup-on"))
        else:
            default = _startup_binding() if args.action != "stop" else None
            result = launcher.tray_action(args.action, args.generation, default_binding=default,
                                          details=args.details and args.action == "status")
    except (OSError, ValueError, IndexErrorState, WriteError, sqlite3.Error) as error:
        result = {"state": "retry", "error": str(error)}
    print(json.dumps(result))
    return 0


def _mcp(args: argparse.Namespace) -> int:
    if args.offline:
        raise ValueError(f"发行版的 MCP 需要工作台后台。{_PANEL_HINT}")
    from .cli import _settings
    from .mcp_server import run_stdio

    binding = _selection(args)
    if args.home is None:
        args.config = binding.config
    args.library_id = binding.library_id
    config, modules = _settings(args)
    # The deployment selects the listener only. Keep the MCP role, path, modules and pinned ID.
    default = _read_default(_default_file())
    if default is not None and default.config != config.path:
        primary = load_config(default.config)
        if primary.home is not None and RoleRegistry(primary.home).read().get(binding.library_id) == config.path:
            config = replace(config, server=primary.server)
    run_stdio(config, modules, online=True, library_id=binding.library_id)
    return 0


def _show_open_error(error: Exception) -> None:
    message = ("无法打开 EchoMemo 工作台。请核对绑定的角色及服务端口。\n"
               "可在解压目录打开 PowerShell，运行 .\\EchoMemo.exe panel status | Out-Host，"
               "或将 status 换成 logs 查看启动日志。\n\n"
               f"{error}")
    if os.name == "nt":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "EchoMemo", 0x10)
    elif sys.stderr is not None:
        print(message, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv[:1] == ["__tray"]:
            return _tray(argv[1:])
        from . import cli

        if not argv or argv[0] == "panel":
            parser = argparse.ArgumentParser(prog="EchoMemo.exe panel")
            cli.add_panel_arguments(parser, require_config=False)
            return _panel(parser.parse_args(argv[1:]))

        parser = argparse.ArgumentParser(prog="EchoMemo.exe", description="EchoMemo local Markdown memory engine")
        commands = cli._add_commands(parser, portable=True)
        bind = commands.add_parser("bind", help="verify and save the default role for this distribution")
        bind.add_argument("--config", type=Path, required=True, help="role config.toml")
        bind.add_argument("--home", type=Path, help="data root for a default role in a custom subdirectory")
        bind.add_argument("--also-config", type=Path, action="append", default=[],
                          help="include an existing library at initial setup (repeatable)")
        bind.add_argument("--library-id", help="confirm the target library when changing the default role")
        args = parser.parse_args(argv)
        if args.command == "bind":
            return _bind(args)
        if args.command == "mcp":
            return _mcp(args)
        return cli._run(args)
    except (ImportError, OSError, ValueError, IndexErrorState, WriteError, sqlite3.Error) as error:
        if not argv:
            _show_open_error(error)
        else:
            print(f"EchoMemo {argv[0]}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
