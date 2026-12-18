"""EchoMemo command-line entry point."""

import argparse
from contextlib import closing
from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys

from .config import ConfigError, PROFILE_ENVIRONMENTS, load_config, role_timezone, select_config_path
from .errors import IndexErrorState, WriteError
from .installer import DEMO_SAMPLES
from .modules import load_modules
from .share_cli import add_share_command


def _settings(args: argparse.Namespace):
    if args.modules and getattr(args, "library_id", None) is not None:
        raise ConfigError("Pinned roles use their own modules.toml. Omit --modules.")
    path = select_config_path(args.config, home=args.home, environment=args.env, profile=args.profile)
    config = load_config(path)
    if args.home is not None and (config.environment, config.profile) != (args.env, args.profile):
        raise ConfigError(f"The role identity in {config.path} does not match --env and --profile")
    if not config.memory.memory_dir.is_dir():
        raise ConfigError(f"Directory unavailable: {config.memory.memory_dir}")
    return config, load_modules(config, args.modules)


def _doctor(args: argparse.Namespace) -> int:
    config, registry = _settings(args)
    if args.mcp_args:
        from .recovery import existing_library_id

        if args.modules is not None:
            raise ConfigError("Pinned roles use their own modules.toml. Omit --modules.")
        identity = existing_library_id(config.memory.memory_dir, config.role_key)
        print(json.dumps(["mcp", "--config", str(config.path), "--library-id", identity]))
        return 0
    with closing(sqlite3.connect(":memory:")) as database:
        database.execute("CREATE VIRTUAL TABLE doctor_fts USING fts5(body)")

    from .daemon_control import PROTOCOL, package_version

    print(f"EchoMemo doctor (local client {package_version()}, protocol v{PROTOCOL})")
    print(f"  Python {sys.version.split()[0]} / SQLite {sqlite3.sqlite_version} / FTS5 OK")
    print(f"  Role: {config.environment}/{config.profile}")
    print(f"  Memory: {config.memory.memory_dir}")
    print(f"  Vault:  {config.memory.vault_dir or '(not configured)'}")
    print(f"  Data:   {config.data_dir}")
    print(f"  Time zone: {config.memory.timezone.key}")
    print(f"  Bind: {config.server.host}:{config.server.port}")
    print(f"  Modules: {', '.join(registry.specs)}")

    print("  Configuration and paths OK")
    return 0


def _rebuild(args: argparse.Namespace) -> int:
    from .writer import Writer

    config, registry = _settings(args)
    if args.from_markdown:
        from .rebuild_text import rebuild_text
        print(json.dumps(rebuild_text(config, registry), ensure_ascii=False, indent=2))
        return 0
    result = Writer(config, modules=registry).rebuild()
    print(json.dumps(asdict(result), ensure_ascii=False))
    return 0


def _recover(args: argparse.Namespace) -> int:
    from .indexer import Indexer
    from .recovery import RecoveryPending, RecoveryStore, existing_library_id

    config, modules = _settings(args)
    existing_library_id(config.memory.memory_dir, config.role_key)
    index = Indexer(config, modules, existing=True)

    def publish(db, paths):
        index.reconcile(paths, force_hash=True, connection=db)

    store = RecoveryStore(index.database, index.root, role=config.role_key, publish=publish)
    try:
        result = store.maintenance(args.abort)
    except RecoveryPending as error:
        raise WriteError("recovery_pending", str(error)) from error
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _init(args: argparse.Namespace) -> int:
    from .installer import InstallError, create_profile, install_rule

    try:
        profile_options = (args.home, args.env, args.profile, args.name, args.user_label, args.timezone, args.vault_dir,
                           args.sample, args.from_markdown, args.identity)
        if args.rule_file is None:
            if args.skill_dir is not None or args.uninstall or args.boot_only:
                raise InstallError("--skill-dir, --boot-only and --uninstall require --rule-file")
            if args.home is None or args.profile is None:
                raise InstallError("To create a role, set --home and --profile")
            environment = args.env or "profiles"
            settings = dict(name=args.name, user_label=args.user_label, timezone=args.timezone, vault_dir=args.vault_dir)
            zone = role_timezone(args.timezone if args.timezone is not None else "UTC")
            hint = "未指定 --timezone，默认使用 UTC。首次写入前请核对 config.toml 中的 [memory] timezone。"
            if args.from_markdown:
                from .import_text import import_text
                if args.sample or args.identity is not None:
                    raise InstallError("--from-markdown cannot be combined with --sample or --identity")
                report = import_text(args.from_markdown, args.home, environment, args.profile, **settings)
                report.update(timezone=zone.key, role_date=datetime.now(zone).date().isoformat())
                if args.timezone is None:
                    report["timezone_hint"] = hint
                print(json.dumps(report, ensure_ascii=False, indent=2))
                return 0
            config_path = create_profile(
                args.home, environment, args.profile, sample=args.sample, identity=args.identity, **settings,
            )
            # Publish a usable identity at creation. Workbench discovery never initializes unknown folders.
            from .indexer import Indexer

            config = load_config(config_path, use_environment=False)
            Indexer(config, load_modules(config))
            print(f"EchoMemo role created: {config_path}")
            print(f"Time zone: {zone.key}  Role date: {datetime.now(zone).date()}")
            if args.timezone is None:
                print(hint)
            return 0
        if any(value is not None for value in profile_options):
            raise InstallError("Create a role and install client rules in separate init commands")
        if args.boot_only and args.uninstall:
            raise InstallError("--boot-only cannot be combined with --uninstall")
        changed = install_rule(args.rule_file, uninstall=args.uninstall, boot_only=args.boot_only,
                               skill_directory=args.skill_dir)
    except (InstallError, OSError) as error:
        print(f"EchoMemo init: {error}", file=sys.stderr)
        return 1
    if changed:
        print("EchoMemo rules removed." if args.uninstall else "EchoMemo rules installed.")
    return 0


def _emit_boot(text: str) -> None:
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(text.encode("utf-8") + b"\n")
    else:
        print(text)


def _boot(args: argparse.Namespace) -> int:
    config, registry = _settings(args)
    def emit(text):
        _emit_boot(f"EchoMemo · {config.role_key}\n{text}" if args.library_id is not None else text)

    if not args.offline:
        from .daemon import DaemonClient, DaemonUnavailable

        try:
            with DaemonClient(config, registry, library_id=args.library_id) as client:
                emit(client.boot(refresh=args.refresh))
                return 0
        except DaemonUnavailable:
            pass
    from .briefing import read_offline_cache

    if args.library_id is not None:
        from .roles import verify_binding
        verify_binding(config, registry, args.library_id)
    if not args.refresh and (cached := read_offline_cache(config, registry)) is not None:
        emit(cached.text)
        return 0
    from .service import EchoMemoService

    with EchoMemoService(config, registry) as service:
        emit(service.memory_boot(refresh=args.refresh))
    return 0


def _mcp(args: argparse.Namespace) -> int:
    from .mcp_server import run_stdio

    config, registry = _settings(args)
    run_stdio(config, registry, online=not args.offline, library_id=args.library_id)
    return 0


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .daemon import create_daemon_app

    if args.modules and args.also_config:
        raise ConfigError("Pinned roles use their own modules.toml. Omit --modules.")
    config, registry = _settings(args)
    additional = [load_config(path) for path in args.also_config]
    app = create_daemon_app(config, registry, additional=additional, module_path=args.modules)
    uvicorn.run(app, host=config.server.host, port=config.server.port)
    return 0


def _role_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("--home", type=Path, help="root directory for the role environments")
    command.add_argument("--env", choices=PROFILE_ENVIRONMENTS, help="role environment")
    command.add_argument("--profile", help="role directory name")


def _config_arguments(command: argparse.ArgumentParser, *, default_binding: bool = False) -> None:
    _role_arguments(command)
    config_help = "role config.toml (default: the deployment binding)" if default_binding else (
        "explicit role config.toml (or set ECHOMEMO_CONFIG)")
    command.add_argument("--config", type=Path, help=config_help)
    command.add_argument("--modules", type=Path,
                         help=argparse.SUPPRESS if default_binding else "explicit module overrides")


def add_panel_arguments(command: argparse.ArgumentParser, *, require_config: bool = True) -> None:
    command.add_argument("action", choices=("open", "start", "status", "stop", "restart", "logs"),
                         default="open", nargs="?")
    command.add_argument("--config", type=Path, required=require_config, help="role config.toml")
    command.add_argument("--also-config", type=Path, action="append", default=[],
                         help="verify an additional role on startup (registered libraries appear automatically)")
    command.add_argument("--library-id", help="pin the initialized role, even if the path is later reused")


def _panel(args: argparse.Namespace) -> int:
    from .launcher import run_panel

    return run_panel(args)


def _add_commands(parser: argparse.ArgumentParser, *, portable: bool = False):
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="validate local settings and SQLite FTS5 without writing files")
    _config_arguments(doctor)
    doctor.add_argument("--mcp-args", action="store_true",
                        help="print JSON arguments for one initialized, fixed-role MCP connection")
    doctor.set_defaults(handler=_doctor)
    rebuild = commands.add_parser("rebuild", help="recover pending writes and rebuild the local index")
    _config_arguments(rebuild)
    rebuild.add_argument("--from-markdown", action="store_true",
                         help="offline: build a new database solely from Memory, backing up prior local state")
    rebuild.set_defaults(handler=_rebuild)
    recover = commands.add_parser("recover", help="inspect interrupted writes without retrying them")
    _config_arguments(recover)
    recover.add_argument("--abort", metavar="TX_ID", help="stop the remaining writes and keep files already saved")
    recover.set_defaults(handler=_recover)
    init = commands.add_parser("init", help="create a role (default: profiles) or install client rules")
    init.set_defaults(handler=_init)
    _role_arguments(init)
    init.add_argument("--from-markdown", type=Path, metavar="DIRECTORY",
                      help="import Markdown into a new role (standard demo: examples/shawujing/Memory)")
    init.add_argument("--name", help="display name for the new role")
    init.add_argument("--identity", help="confirmed text of the new role's full Core identity topic")
    init.add_argument("--user-label", help="optional form of address in the new role's greeting")
    init.add_argument("--timezone", help="IANA time zone for memory dates, e.g. Asia/Shanghai (default: UTC)")
    init.add_argument("--vault-dir", type=Path, help="absolute path of an existing notes folder for checking "
                                                    "and opening external references (profiles only)")
    init.add_argument("--sample", choices=DEMO_SAMPLES, help="create a small regression-test fixture")
    init.add_argument("--rule-file", type=Path, help="path to AGENTS.md or another client rules file")
    init.add_argument("--boot-only", action="store_true",
                      help="install shorter rules for use with a Core guide, retaining startup, lookup and proactive recording")
    options = init.add_mutually_exclusive_group()
    options.add_argument("--uninstall", action="store_true", help="remove only the managed rules block")
    options.add_argument("--skill-dir", type=Path, help="install the optional Dreaming skill under this directory")
    boot = commands.add_parser("boot", help="print the current memory briefing as UTF-8 text")
    _config_arguments(boot)
    boot.set_defaults(handler=_boot)
    boot.add_argument("--refresh", action="store_true", help="reconcile Markdown before rebuilding the briefing")
    boot.add_argument("--offline", action="store_true", help="use the selected local library directly")
    mcp = commands.add_parser("mcp", help="start the standard MCP stdio server")
    _config_arguments(mcp, default_binding=portable)
    mcp.set_defaults(handler=_mcp)
    mcp.add_argument("--offline", action="store_true",
                     help=argparse.SUPPRESS if portable else "disable loopback daemon forwarding")
    serve = commands.add_parser("serve", help="start the local EchoMemo daemon")
    _config_arguments(serve)
    serve.add_argument("--also-config", type=Path, action="append", default=[],
                       help="verify an additional role on startup (registered libraries appear automatically)")
    for client in (boot, mcp):
        pin_help = "pin the initialized library for multi-role service or offline use"
        if portable and client is mcp:
            pin_help = "pin the initialized library (required for a different role from the deployment binding)"
        client.add_argument("--library-id", help=pin_help)
    serve.set_defaults(handler=_serve)
    panel = commands.add_parser("panel", help="open and manage the local workbench")
    add_panel_arguments(panel, require_config=not portable)
    panel.set_defaults(handler=_panel)
    add_share_command(commands.add_parser("share", help="inspect and manage local sharing grants"))
    return commands


def _run(args: argparse.Namespace) -> int:
    try:
        return args.handler(args)
    except (ValueError, IndexErrorState, OSError, sqlite3.Error, WriteError) as error:
        print(f"EchoMemo {args.command}: {error}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="echomemo", description="EchoMemo local Markdown memory engine")
    _add_commands(parser)
    return _run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
