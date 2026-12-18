"""Start or reuse a local workbench without depending on a terminal."""

import argparse
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import hmac
from http.client import HTTPConnection, HTTPException
from ipaddress import ip_address
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import socket
import subprocess
import sys
from time import monotonic, sleep
from urllib.parse import urlencode
import webbrowser

from . import windows_tray
from .atomic import replacement
from .config import Config, ServerConfig, load_config, validate_config_location
from .daemon_control import (
    CHALLENGE, CONTROL, PROOF, PROTOCOL, WorkerProcess, group_hosts, package_version, read_payload, signature,
)
from .identity import settings_fingerprint
from .modules import ModuleRegistry, load_modules
from .recovery import existing_library_id, file_lock, routing_library_id


_WAIT = 30.0
_STOP = 30.0
_CONNECT_TIMEOUT = 0.15
_CONTROL_TIMEOUT = 0.8
_MAX_CONTROL_REPLY = 1024 * 1024


def _address(server: ServerConfig) -> str:
    host = f"[{server.host}]" if ":" in server.host else server.host
    return f"http://{host}:{server.port}"


def _panel_url(server: ServerConfig, primary: str, fingerprint: str) -> str:
    fragment = urlencode({"library": primary, "fingerprint": fingerprint})
    return f"{_address(server)}/panel/#{fragment}"


def _post(server: ServerConfig, path: str, **headers) -> dict | None:
    """None means the connection could not be established. An empty result means mismatch."""
    connection = HTTPConnection(server.host, server.port, timeout=_CONNECT_TIMEOUT)
    try:
        try:
            connection.connect()
        except OSError:
            return None
        # An unbound local port should not consume the time allowed for a
        # live service to verify configuration and answer the request.
        connection.sock.settimeout(_CONTROL_TIMEOUT)
        connection.request("POST", CONTROL + path, headers=headers)
        with connection.getresponse() as response:
            if 200 <= response.status < 300:
                data = response.read(_MAX_CONTROL_REPLY + 1)
                if len(data) <= _MAX_CONTROL_REPLY:
                    result = json.loads(data)
                    if isinstance(result, dict):
                        return result
    except (OSError, HTTPException, ValueError):
        pass
    finally:
        connection.close()
    return {}


def _hash_path(config_path: Path) -> str:
    return sha256(os.path.normcase(str(config_path)).encode("utf-8")).hexdigest()


def _directory(config_path: Path) -> Path:
    if os.name == "nt":
        variable, fallback = "LOCALAPPDATA", Path.home() / "AppData" / "Local"
    else:
        variable, fallback = "XDG_STATE_HOME", Path.home() / ".local" / "state"
    base = Path(os.environ.get(variable, ""))
    return (base if base.is_absolute() else fallback) / "echomemo" / "panel" / _hash_path(config_path)


def _new_role(config: Config) -> bool:
    return (config.memory.memory_dir.is_dir() and not (config.data_dir / "index.sqlite").exists()
            and routing_library_id(config.memory.memory_dir) is None)


@dataclass(frozen=True)
class _Target:
    config: Config
    modules: ModuleRegistry
    additional: list[Config]
    bindings: dict[str, str]
    primary: str

    @classmethod
    def load(cls, config_path: Path, also: list[Path], pinned: str | None, *, config: Config | None = None):
        if config is None:
            config = load_config(config_path)
        modules = load_modules(config)
        additional = [load_config(path) for path in also]
        if additional:
            from .roles import fixed_routes

            routes = fixed_routes([config, *additional])
            primary = next(iter(routes))
        else:
            routes = {}
            primary = existing_library_id(config.memory.memory_dir, config.role_key)
        if pinned is not None and pinned != primary:
            raise ValueError("The configured path no longer contains the library pinned by this shortcut.")
        bindings = {primary: settings_fingerprint(config, modules)}
        for library, slot in routes.items():
            if library != primary:
                bindings[library] = settings_fingerprint(slot.config, load_modules(slot.config))
        return cls(config, modules, additional, bindings, primary)

    @property
    def server(self) -> ServerConfig:
        return self.config.server

    def matches(self, reply: dict | None) -> bool:
        # A shortcut pins what it opens. Other libraries may appear or disappear independently.
        bindings = reply.get("bindings") if reply else None
        return (reply is not None and reply.get("protocol") == PROTOCOL
                and reply.get("version") == package_version() and isinstance(bindings, dict)
                and all(bindings.get(key) == value for key, value in self.bindings.items()))

    @property
    def url(self) -> str:
        return _panel_url(self.server, self.primary, self.bindings[self.primary])

@dataclass(frozen=True)
class _TrayTarget:
    generation: str
    also: tuple[str, ...]
    libraries: tuple[str, ...]
    fingerprint: str
    role_name: str
    role_key: str

    @classmethod
    def new(cls, target: _Target, generation: str | None = None) -> "_TrayTarget":
        # Preserve the tray record format, but pin only the entry. Recovery rediscovers its siblings.
        return cls(generation or token_hex(16), (), (target.primary,), target.bindings[target.primary],
                   target.config.persona.self_name, target.config.role_key)

    @classmethod
    def read(cls, record: dict, primary: str) -> "_TrayTarget":
        generation, also, libraries, fingerprint = (
            record[name] for name in ("generation", "also", "libraries", "fingerprint"))
        role_name, role_key = record.get("role_name"), record.get("role_key")
        if role_name is None and role_key is None and isinstance(record.get("role"), str):
            role_name, separator, role_key = record["role"].rpartition(" (")
            if separator and role_key.endswith(")"):
                role_key = role_key[:-1]
            else:
                role_name, role_key = record["role"], ""
        if (not _hex(generation, 32) or not isinstance(also, list)
                or not all(isinstance(path, str) and Path(path).is_absolute() for path in also)
                or not isinstance(libraries, list) or primary not in libraries
                or not all(_hex(library, 32) for library in libraries)
                or not _hex(fingerprint, 64) or not isinstance(role_name, str) or not isinstance(role_key, str)):
            raise ValueError("Invalid tray target")
        return cls(generation, tuple(also), tuple(libraries), fingerprint, role_name, role_key)


def _hex(value: object, length: int) -> bool:
    return isinstance(value, str) and len(value) == length and re.fullmatch(r"[0-9a-f]+", value) is not None


@dataclass(frozen=True)
class _Instance:
    server: ServerConfig
    secret: str
    primary: str
    tray: _TrayTarget | None = None
    stopping: bool = False

    def _identity(self, challenge: str, *, details: bool = False) -> dict | None:
        headers = {CHALLENGE: challenge}
        if details:
            headers[PROOF] = signature(self.secret, "details", challenge)
        reply = _post(self.server, "/control", **headers)
        proof = reply.get("proof") if reply else None
        if _hex(proof, 64) and hmac.compare_digest(proof, signature(self.secret, "identity", challenge)):
            return reply
        return None

    def verified(self, challenge: str) -> bool:
        return self._identity(challenge) is not None

    def read(self, action: str) -> dict | None:
        """Return None for a closed listener and an empty result for legacy or mismatched responses."""
        challenge = token_hex(16)
        reply = _post(self.server, "/control", **{CHALLENGE: challenge,
                                                 PROOF: signature(self.secret, action, challenge)})
        if reply is None:
            return None
        return read_payload(reply, self.secret, action, challenge) or {}

    def inspect(self, *, details: bool = False) -> tuple[WorkerProcess | None, list[dict]]:
        challenge = token_hex(16)
        reply = self._identity(challenge, details=details)
        if reply is None:
            return None, []
        names = {self.tray.role_key: self.tray.role_name} if self.tray is not None else {}
        return WorkerProcess.from_reply(reply, self.secret, challenge), group_hosts(reply.get("hosts", []), names)

    def stop(self) -> bool:
        challenge = token_hex(16)
        if not self.verified(challenge):
            return False
        # A listener that replaced the verified process can see only this
        # per-challenge signature. The process key is never sent over HTTP.
        _post(self.server, "/control", **{CHALLENGE: challenge, PROOF: signature(self.secret, "stop", challenge)})
        return True


class _Launcher:
    def __init__(self, config_path: Path):
        self.path = validate_config_location(config_path)
        self.directory = _directory(self.path)
        self.state = self.directory / "instance.json"
        self.log = self.directory / "service.log"
        self.lifetime = self.directory / "running.lock"
        self.commands = self.directory / "command.lock"

    def _instance(self, pinned: str | None = None) -> _Instance | None:
        try:
            data = self.state.read_bytes()
        except FileNotFoundError:
            return None
        try:
            record = json.loads(data)
            host, port = record["server"]["host"], record["server"]["port"]
            secret, primary = record["secret"], record["primary"]
            if (not isinstance(host, str) or not ip_address(host).is_loopback
                    or type(port) is not int or not 1 <= port <= 65535
                    or not _hex(secret, 64) or not _hex(primary, 32)):
                raise ValueError
            tray_record = record.get("tray")
            tray = None if tray_record is None else _TrayTarget.read(tray_record, primary)
            stopping = record.get("stopping", False)
            if type(stopping) is not bool:
                raise ValueError
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("The local service state is invalid.") from error
        if pinned is not None and primary != pinned:
            raise ValueError("The managed service belongs to a different library than the one pinned.")
        return _Instance(ServerConfig(host, port), secret, primary, tray, stopping)

    def _save(self, instance: _Instance) -> None:
        with replacement(self.state, json.dumps(asdict(instance)).encode("ascii")):
            pass

    def _retire(self, instance: _Instance) -> None:
        if instance.tray is not None:
            self._save(replace(instance, tray=None))
            windows_tray.retire(self.directory.name, instance.tray.generation)

    def _clear_stopped(self, instance: _Instance | None, *, timeout: float) -> None:
        with file_lock(self.lifetime, timeout=timeout):
            self.state.unlink(missing_ok=True)
            if instance is not None and instance.tray is not None:
                windows_tray.retire(self.directory.name, instance.tray.generation)

    def _stop(self, pinned: str | None) -> bool:
        deadline = monotonic() + _STOP
        instance = self._instance(pinned)
        if instance is not None and instance.tray is not None and not instance.stopping:
            # Keep the tray until the worker really exits, and prevent a
            # delayed shutdown from being treated as an unexpected crash.
            self._save(replace(instance, stopping=True))
        while True:
            # The same lock also cancels a pending child that has yet to
            # claim its start. A dead process releases it automatically.
            try:
                self._clear_stopped(instance, timeout=0)
                return False
            except TimeoutError:
                pass
            if instance is not None and instance.stop():
                try:
                    self._clear_stopped(instance, timeout=max(0, deadline - monotonic()))
                    return True
                except TimeoutError as error:
                    raise ValueError(f"The service is still stopping. Check panel status. See {self.log}") from error
            if monotonic() >= deadline:
                raise ValueError(f"The managed service did not confirm shutdown. See {self.log}")
            sleep(0.15)

    def _spawn(self, target: _Target, tray: _TrayTarget | None = None) -> tuple[_Instance, subprocess.Popen]:
        instance = _Instance(target.server, token_hex(32), target.primary, tray)
        self._save(instance)
        options = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
                   if os.name == "nt" else {"start_new_session": True})
        python = Path(sys.executable)
        if os.name == "nt" and python.name.lower() == "pythonw.exe":
            python = python.with_name("python.exe")
        flags = ["-I", "-X", "utf8"] if sys.flags.isolated else ["-P"]
        payload = json.dumps({
            "config": str(target.config.path), "also": [str(config.path) for config in target.additional],
            "primary": target.primary, "bindings": target.bindings, "secret": instance.secret,
            "recovering": tray is not None,
        }).encode("ascii")
        process = subprocess.Popen(
            [str(python), *flags, "-m", "echomemo.launcher"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, **options,
        )
        with process.stdin as channel:
            channel.write(payload)
        return instance, process

    def _start(self, target: _Target, *,
               recovering: _TrayTarget | None = None) -> tuple[_Instance | None, WorkerProcess | None]:
        instance = self._instance()
        process = None
        deadline = monotonic() + _WAIT
        try:
            while True:
                selected = instance is not None and instance.server == target.server
                authenticated = instance.read("open") if selected else None
                if target.matches(authenticated):
                    return self._ready(instance, WorkerProcess.from_payload(authenticated))
                reply = authenticated
                # A legacy shortcut can explicitly request a sibling discovered after startup.
                if not selected or authenticated == {} or (authenticated and target.additional
                        and (authenticated.get("bindings") or {}).get(target.primary) == target.bindings[target.primary]):
                    reply = _post(target.server, "/status")
                if target.matches(reply):
                    if selected:
                        challenge = token_hex(16)
                        identity = instance._identity(challenge)
                        if identity is not None:
                            return self._ready(instance, WorkerProcess.from_reply(identity, instance.secret, challenge))
                    if process is None and recovering is None:
                        if instance is not None and instance.tray is not None:
                            try:
                                with file_lock(self.lifetime, timeout=0):
                                    self._retire(instance)
                            except TimeoutError:
                                pass
                        return None, None
                    raise ValueError("The service that answered was not the one just launched.")
                if reply is not None:
                    raise ValueError("The port is serving a different library, configuration, or EchoMemo version.")
                if process is not None and process.poll() is not None:
                    raise ValueError(f"The service exited before it was ready. See {self.log}")
                if monotonic() >= deadline:
                    raise ValueError(f"The service did not become ready. See {self.log}")
                if process is None:
                    try:
                        with file_lock(self.lifetime, timeout=0):
                            if instance is not None and recovering is None:
                                self._retire(instance)
                            instance, process = self._spawn(target, recovering)
                    except TimeoutError:
                        if instance is not None and instance.server != target.server:
                            raise ValueError("The managed service uses the previous address. Run panel restart.") from None
                sleep(0.08)
        except (OSError, ValueError, KeyboardInterrupt) as error:
            if process is not None and process.poll() is None:
                # A Windows venv launcher can have a separate Python process.
                # Keep its control record and request the same graceful stop
                # used after readiness. Never terminate either process here.
                instance.stop()
                reason = str(error) or "Startup was interrupted."
                raise ValueError(
                    f"{reason} The service may still be starting or stopping. "
                    f"Check panel status or panel stop. See {self.log}"
                ) from error
            raise

    def _ready(self, instance: _Instance, worker: WorkerProcess | None) -> tuple[_Instance, WorkerProcess | None]:
        if instance.stopping:
            raise ValueError(f"The managed service is still stopping. See {self.log}")
        return instance, worker

    def _status(self, also: list[Path], pinned: str | None) -> str:
        instance = self._instance(pinned)
        if instance is not None and instance.verified(token_hex(16)):
            reply = instance.read("open") or _post(instance.server, "/status") or {}
            service = f"Managed service at {_address(instance.server)}/panel/"
            status = f"{service} (EchoMemo {reply.get('version', '?')}, protocol v{reply.get('protocol', '?')})."
            if instance.stopping:
                return status + " Stopping."
            bindings = reply.get("bindings") or {}
            if not bindings.get(instance.primary):
                return status + " Role configuration unavailable or changed. Check doctor, then panel restart."
            if reply.get("protocol") != PROTOCOL or reply.get("version") != package_version():
                return status + " Client version differs. Restart with the matching program."
            return status
        config = load_config(self.path)
        if pinned is None and not also and _new_role(config):
            if _post(config.server, "/status") is not None:
                return "The configured port is occupied by a different service."
            return "The new role has no running service."
        target = _Target.load(self.path, also, pinned)
        reply = _post(target.server, "/status")
        if target.matches(reply):
            return (f"Foreground service at {_address(target.server)}/panel/ "
                    f"(EchoMemo {package_version()}, protocol v{PROTOCOL}).")
        if reply is not None:
            return "The configured port is occupied by a different service, library, or version."
        try:
            with file_lock(self.lifetime, timeout=0):
                return "No managed service is running."
        except TimeoutError:
            return "The managed service is starting, stopping, or unreachable."

    def _show_tray(self, entry: Path, instance: _Instance, target: _Target, startup: bool) -> None:
        tray = _TrayTarget.new(target, instance.tray.generation if instance.tray else None)
        if tray != instance.tray:
            self._save(replace(instance, tray=tray))
        windows_tray.launch(entry, self.path, self.directory.name, tray.generation, startup=startup)

    def stop_for_update(self, primary: str, expected: WorkerProcess) -> None:
        """Only stop the exact managed worker that accepted the user's update."""
        with file_lock(self.commands, timeout=_WAIT):
            instance = self._instance(primary)
            if not instance or instance.stopping or instance.inspect()[0] != expected:
                raise ValueError("后台已经更换，已取消切换。")
            if not self._stop(primary):
                raise ValueError("未能确认原后台退出，请检查运行状态。")

    def run(self, action: str, also: list[Path], pinned: str | None, *,
            tray_entry: Path | None = None, startup: bool = False) -> str:
        if action == "logs":
            from .service_log import recent_log

            content = recent_log(self.log, export=True)["text"].strip() or "No service log yet."
            return f"{self.log}\n{content}"
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with file_lock(self.commands, timeout=_WAIT + _STOP):
            if action == "stop":
                if self._stop(pinned):
                    return "Managed service stopped."
                return "No managed service is running. A foreground service stops with Ctrl+C."
            if action == "status":
                return self._status(also, pinned)
            config = None
            if pinned is None and not also:
                config = load_config(self.path)
                if _new_role(config):
                    if _post(config.server, "/status") is not None:
                        raise ValueError("The configured port is occupied by a different service.")
                    # The foreground single-role daemon uses the same indexer
                    # for the first start. A shortcut can pin the ID afterwards.
                    from .indexer import Indexer
                    Indexer(config, load_modules(config))
            target = _Target.load(self.path, also, pinned, config=config)
            if action == "restart":
                self._stop(pinned)
                if _post(target.server, "/status") is not None:
                    raise ValueError("The port is occupied. Stop its service at the entry that started it.")
            instance, worker = self._start(target)
            if tray_entry is not None and instance is not None and worker is not None:
                self._show_tray(tray_entry, instance, target, startup)
        if action == "open" and not webbrowser.open(target.url, new=2):
            raise ValueError(f"Could not open a browser. Open {target.url}")
        kind = "Managed" if instance is not None else "Foreground"
        return f"{kind} service ready at {target.url}"

    def tray_action(self, action: str, generation: str, *, details: bool = False,
                    default_binding: tuple[Path, str] | None = None,
                    set_startup: Callable[[], bool] | None = None) -> dict:
        gone = {"state": "gone"}
        if not self.directory.is_dir():
            return gone
        with file_lock(self.commands, timeout=_WAIT + _STOP):
            instance = self._instance()
            tray = instance.tray if instance is not None else None
            if tray is None or tray.generation != generation:
                return gone
            if action == "stop":
                self._stop(instance.primary)
                return gone

            startup = not instance.stopping and not tray.also and default_binding == (self.path, instance.primary)
            snapshot = {"state": "retry", "role_name": tray.role_name, "role_key": tray.role_key,
                        "startup": startup, "stopping": instance.stopping}
            try:
                if set_startup is not None:
                    if startup:
                        snapshot["startup_enabled"] = set_startup()
                    return snapshot
                if instance.stopping:
                    try:
                        self._clear_stopped(instance, timeout=0)
                        return gone
                    except TimeoutError:
                        snapshot["error"] = f"The service is still stopping. See {self.log}"
                    if action == "open":
                        return snapshot
                opened = instance.read("open") if action == "open" else None
                if action == "open" and opened is None:
                    return snapshot
                if opened:
                    worker, hosts = WorkerProcess.from_payload(opened), []
                else:
                    worker, hosts = instance.inspect(details=details)
                if worker is None and action == "recover" and not instance.stopping:
                    target = _Target.load(self.path, [Path(path) for path in tray.also], instance.primary)
                    if set(target.bindings) != set(tray.libraries) or target.server != instance.server:
                        raise ValueError("The role set or service address changed. Run panel restart.")
                    tray = replace(tray, fingerprint=target.bindings[target.primary],
                                   role_name=target.config.persona.self_name, role_key=target.config.role_key)
                    _, worker = self._start(target, recovering=tray)
                    snapshot.update(role_name=tray.role_name, role_key=tray.role_key)
                if worker is None:
                    return snapshot
                url = _panel_url(instance.server, instance.primary, tray.fingerprint)
                snapshot.update(state="running", url=url, **asdict(worker))
                if action == "open":
                    reply = opened or _post(instance.server, "/status")
                    bindings = reply.get("bindings") if reply else None
                    if (not reply or reply.get("version") != package_version() or reply.get("protocol") != PROTOCOL
                            or not isinstance(bindings, dict) or not _hex(bindings.get(instance.primary), 64)):
                        raise ValueError("The selected libraries could not be confirmed.")
                    url = _panel_url(instance.server, instance.primary, bindings[instance.primary])
                    snapshot["url"] = url
                    if not webbrowser.open(url, new=2):
                        raise ValueError(f"Could not open a browser. Open {url}")
                if details:
                    snapshot["hosts"] = hosts
            except (OSError, ValueError) as error:
                snapshot["error"] = str(error)
            return snapshot


def run_panel(args: argparse.Namespace, *, tray_entry: Path | None = None, startup: bool = False) -> int:
    message = _Launcher(args.config).run(args.action, args.also_config, args.library_id,
                                        tray_entry=tray_entry, startup=startup)
    if sys.stdout is not None:
        print(message)
    return 0


def gui_main() -> int:
    """Windowless desktop entry. Show an actionable error when it cannot open."""
    import ctypes
    import sqlite3
    from .cli import add_panel_arguments
    from .errors import IndexErrorState

    parser = argparse.ArgumentParser(prog="echomemo-panel")
    add_panel_arguments(parser)
    args = parser.parse_args()
    try:
        message = _Launcher(args.config).run(args.action, args.also_config, args.library_id)
        if args.action not in {"open", "start"} and os.name == "nt":
            ctypes.windll.user32.MessageBoxW(None, message, "EchoMemo", 0x40)
    except (OSError, ValueError, IndexErrorState, sqlite3.Error) as error:
        if os.name == "nt":
            ctypes.windll.user32.MessageBoxW(None, str(error), "EchoMemo", 0x10)
        elif sys.stderr is not None:
            print(error, file=sys.stderr)
        return 1
    return 0


def _worker() -> int:
    """Managed child. Avoid logging configuration, credentials, and request data."""
    import logging
    stage = "checking the selected roles"
    try:
        request = json.load(sys.stdin.buffer)
        launcher = _Launcher(Path(request["config"]))
        with file_lock(launcher.lifetime, timeout=_WAIT):
            instance = launcher._instance()
            if instance is None or instance.secret != request["secret"]:
                return 1
            from .service_log import ServiceLog, fault_location

            service_log = ServiceLog(launcher.log)
            try:
                service_log.event(f"EchoMemo {package_version()} / protocol v{PROTOCOL} starting (PID {os.getpid()}).")
                if request.get("recovering"):
                    service_log.event("Restarting after an unexpected exit.", level=logging.WARNING)
                target = _Target.load(launcher.path, [Path(path) for path in request["also"]], request["primary"])
                if target.bindings != request["bindings"] or target.server != instance.server:
                    raise ValueError("Role settings changed during startup.")
                stage = "preparing the daemon"
                import uvicorn
                from .daemon import create_daemon_app
                from .daemon_control import Control

                app = create_daemon_app(target.config, target.modules, additional=target.additional,
                                        control=Control(instance.secret, lambda: setattr(server, "should_exit", True),
                                                        windows_tray.current_process()), service_log=service_log)
                server = uvicorn.Server(uvicorn.Config(app, host=target.server.host, port=target.server.port,
                                                       log_config=None, access_log=False))
                stage = "binding the local listener"
                family = socket.AF_INET6 if ":" in target.server.host else socket.AF_INET
                with socket.socket(family) as listener:
                    # Windows ordinarily allows multiple binds with SO_REUSEADDR.
                    # Claim the port exclusively before serving workbench requests.
                    if os.name == "nt":
                        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    else:
                        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    listener.bind((target.server.host, target.server.port))
                    stage = "starting the local listener"
                    server.run(sockets=[listener])
                if not server.started:
                    raise RuntimeError("Listener did not start.")
                service_log.event("EchoMemo stopped.")
            except (Exception, SystemExit) as error:
                service_log.event(f"EchoMemo failed while {stage} ({fault_location(error)}).", level=logging.ERROR)
                return 1
            finally:
                service_log.close()
        return 0
    except (Exception, SystemExit):
        return 1


if __name__ == "__main__":
    raise SystemExit(_worker())
