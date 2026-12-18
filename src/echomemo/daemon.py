"""Match the configured local daemon before forwarding an EchoMemo request."""

from collections.abc import Mapping
from contextlib import asynccontextmanager
from ipaddress import ip_address
import logging
import re
from typing import Literal, TYPE_CHECKING

import anyio
import httpx

from .config import Config
from .daemon_control import PROTOCOL, package_version
from .errors import WriteError
from .host_connections import HEARTBEAT_SECONDS, HostConnections
from .identity import settings_fingerprint as daemon_fingerprint
from .modules import ModuleRegistry
from .service_log import ServiceLog, fault_location

if TYPE_CHECKING:
    from fastapi import FastAPI


_CALL = f"/_echomemo/v{PROTOCOL}/call"
_HOST = f"/_echomemo/v{PROTOCOL}/host"
_LIBRARY_HEADER = "X-EchoMemo-Library"
_CONFIG_HEADER = "X-EchoMemo-Configuration"
_VERSION_HEADER = "X-EchoMemo-Version"
_HOST_HEADER = "X-EchoMemo-Host"
_HOST_TIMEOUT = httpx.Timeout(2, connect=0.4, pool=0.4)
_EARLY_FAILURES = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class DaemonUnavailable(RuntimeError):
    """The current call can safely use the local service."""


def _http_error(error: WriteError) -> int:
    if error.code in {"not_found", "section_not_found"}:
        return 404
    if error.code == "conflict":
        return 409
    if error.code in {"recovery_pending", "lock_timeout"}:
        return 503
    return 400


def _local_client(request) -> bool:
    if "origin" in request.headers:
        return False
    try:
        return ip_address(request.url.hostname).is_loopback
    except ValueError:
        return False


def create_daemon_app(config: Config, modules: ModuleRegistry, *, additional=(), module_path=None,
                      control=None, service_log: ServiceLog | None = None) -> "FastAPI":
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel, ConfigDict
    from .indexer import Indexer
    from .reading_store import dispatch_call
    from .recovery import existing_library_id
    from .roles import RoleDirectory, RoleSlot, checked_settings, fixed_routes

    class _RemoteCall(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        tool: str
        arguments: dict[str, object]
        metadata: dict[str, str] | None = None

    class _HostEvent(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        action: Literal["check", "open", "renew", "close"]
        name: str = ""
        version: str = ""

    if additional:
        routes = fixed_routes([config, *additional])
    else:
        # A single profile may be starting for the first time.
        Indexer(config, modules)
        identity = existing_library_id(config.memory.memory_dir, config.role_key)
        routes = {identity: RoleSlot(config, identity, module_path)}

    # Additional roles accept MCP calls only through a session opened for that exact library.
    directory = RoleDirectory(routes)
    hosts = HostConnections()
    running_version = package_version()

    async def expire_hosts():
        while True:
            await anyio.sleep(HEARTBEAT_SECONDS)
            hosts.expire()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(expire_hosts)
                if check_updates is not None:
                    tasks.start_soon(check_updates)
                try:
                    yield
                finally:
                    tasks.cancel_scope.cancel()
        finally:
            for _, slot in directory.snapshot():
                slot.close()

    app = FastAPI(title="EchoMemo", lifespan=lifespan)

    if service_log is not None:
        @app.exception_handler(Exception)
        async def internal_error(request: Request, error: Exception):
            endpoint = getattr(request.scope.get("endpoint"), "__name__", "request")
            service_log.event(f"Unexpected failure in {endpoint} ({fault_location(error)}).", level=logging.ERROR)
            return JSONResponse({"code": "internal_error"}, status_code=500)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.post(_HOST, include_in_schema=False)
    def host(request: Request, payload: _HostEvent):
        identity = request.headers.get(_LIBRARY_HEADER)
        fingerprint = request.headers.get(_CONFIG_HEADER)
        if not _local_client(request):
            return JSONResponse(status_code=403, content={"code": "origin"})
        if not identity or not fingerprint or request.headers.get(_VERSION_HEADER) != running_version:
            return JSONResponse(status_code=409, content={"code": "daemon_mismatch"})
        slot = directory.get(identity, discover=payload.action in {"check", "open"})
        if slot is None:
            return JSONResponse(status_code=409, content={"code": "daemon_mismatch"})
        binding = {"protocol": PROTOCOL, "version": running_version, "library_id": identity,
                   "fingerprint": fingerprint}
        if payload.action in {"check", "open"}:
            try:
                current, _, actual = checked_settings(slot.config, identity, slot.module_path)
            except WriteError:
                actual = None
            if actual != fingerprint:
                return JSONResponse(status_code=409, content={"code": "daemon_mismatch"})
            if payload.action == "open":
                return {**binding, "id": hosts.open(identity, fingerprint, current.role_key,
                                                    payload.name, payload.version)}
        elif not hosts.check(request.headers.get(_HOST_HEADER, ""), identity, fingerprint, payload.action):
            return JSONResponse(status_code=409, content={"code": "daemon_unavailable"})
        return {**binding, "ok": True}

    @app.post(_CALL, include_in_schema=False)
    def call(request: Request, payload: _RemoteCall):
        identity = request.headers.get(_LIBRARY_HEADER)
        fingerprint = request.headers.get(_CONFIG_HEADER)
        host_id = request.headers.get(_HOST_HEADER)
        slot = directory.get(identity) if host_id is not None else routes.get(identity)
        mismatch = JSONResponse(status_code=409, content={"code": "daemon_mismatch"})
        if slot is None or slot.retired or not fingerprint or "origin" in request.headers:
            return mismatch
        if host_id is not None:
            if not _local_client(request) or not hosts.check(host_id, identity, fingerprint):
                return JSONResponse(status_code=409, content={"code": "daemon_unavailable"})

        def invoke(tool, arguments):
            with slot.acquire(fingerprint) as service:
                if service is None:
                    raise WriteError("daemon_mismatch", "The selected role's configuration changed")
                return service.invoke(tool, arguments)

        try:
            if host_id is None:
                value = invoke(payload.tool, payload.arguments)
            else:
                value = dispatch_call(slot.config, identity, invoke, payload.metadata, payload.tool, payload.arguments)
            return {"fingerprint": fingerprint, "value": value}
        except WriteError as error:
            if error.code == "daemon_mismatch":
                return mismatch
            status = _http_error(error)
            if service_log is not None and status >= 500:
                service_log.event(f"MCP operation unavailable ({error.code}).", level=logging.WARNING)
            return JSONResponse(status_code=status,
                                content={"fingerprint": fingerprint, "error": error.as_dict()})

    from .daemon_control import install as install_control
    from .panel import install
    install_control(app, directory, control, connections=hosts.snapshot)
    managed = (config.path, control.process) if control and control.process and not additional else None
    check_updates = install(app, directory, _http_error, connections=hosts.snapshot,
                            service_log=service_log, managed=managed)
    return app


def _safe_to_replay(tool: str, arguments: Mapping[str, object]) -> bool:
    if tool == "memory_recall" and arguments.get("method") == "vector":
        return False  # A lost response may already have incurred provider charges.
    if tool == "memory_write":
        return False
    if tool == "memory_manage":
        return arguments.get("action") in {"audit", "list_modules", "dream_digest", "trash_list", "trash_read"}
    return True


class DaemonClient:
    """Forward to the selected profile and distinguish failure before delivery."""

    def __init__(self, config: Config, modules: ModuleRegistry, *, timeout: float = 30.0,
                 transport: httpx.BaseTransport | None = None, library_id: str | None = None):
        host = config.server.host
        address = f"[{host}]" if ":" in host else host
        self.target = f"{config.environment}/{config.profile} at {address}:{config.server.port}"
        self.config = config
        self.fingerprint = daemon_fingerprint(config, modules)
        self.library_id = library_id
        self._host_library: str | None = None
        self.host_id: str | None = None
        headers = {_CONFIG_HEADER: self.fingerprint}
        if library_id is not None and not re.fullmatch("[0-9a-f]{32}", library_id):
            raise WriteError("binding_unavailable", "Expected the library ID from .echomemo-initialized")
        options = dict(
            base_url=f"http://{address}:{config.server.port}", headers=headers,
            timeout=httpx.Timeout(timeout, connect=0.4, pool=0.4), trust_env=False,
            follow_redirects=False, transport=transport,
        )
        self.client = httpx.Client(**options)
        # Keep reads fast. A stale socket makes an interrupted append unsafe to retry.
        self.writes = self.client if transport is not None else httpx.Client(
            **options, limits=httpx.Limits(max_keepalive_connections=0)
        )

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        self.client.close()
        if self.writes is not self.client:
            self.writes.close()

    def _mismatch(self) -> WriteError:
        return WriteError("daemon_mismatch", f"The listening service does not match {self.target}. "
                          "Check the selected profile, port and installed version, or use --offline.")

    def host_unavailable(self, **details) -> WriteError:
        return WriteError("daemon_unavailable", f"无法连接 EchoMemo 工作台的守护服务（{self.target}）。"
                          "请双击 EchoMemo.exe 打开工作台，或在终端运行 EchoMemo.exe panel start，"
                          "再重新连接宿主。", **details)

    def _host_mismatch(self) -> WriteError:
        return WriteError("daemon_mismatch", f"守护服务与当前 EchoMemo 不匹配（{self.target}）。"
                          "请在工作台核对服务版本、端口、角色和配置，再重新连接宿主。")

    def _routing_identity(self) -> str | None:
        if self.library_id is not None:
            return self.library_id
        from .recovery import LibraryStateError, routing_library_id

        try:
            return routing_library_id(self.config.memory.memory_dir)
        except (LibraryStateError, OSError) as error:
            raise WriteError("binding_unavailable", str(error)) from error

    def _host_request(self, identity: str | None, action: str, **metadata) -> dict:
        if identity is None:
            raise self.host_unavailable()
        version = package_version()
        headers = {_LIBRARY_HEADER: identity, _VERSION_HEADER: version}
        if self.host_id is not None:
            headers[_HOST_HEADER] = self.host_id
        try:
            response = self.client.post(_HOST, headers=headers, json={"action": action, **metadata},
                                        timeout=_HOST_TIMEOUT)
        except httpx.HTTPError as error:
            raise self.host_unavailable() from error
        try:
            result = response.json()
        except ValueError:
            result = None
        if result == {"code": "daemon_unavailable"}:
            raise self.host_unavailable(session_ended=True)
        expected = {"protocol": PROTOCOL, "version": version, "library_id": identity,
                    "fingerprint": self.fingerprint}
        if response.is_success and isinstance(result, dict) and all(result.get(k) == v for k, v in expected.items()):
            if action == "open" and isinstance(key := result.get("id"), str) and re.fullmatch("[a-f0-9]{32}", key):
                return result
            if action != "open" and result.get("ok") is True:
                return result
        raise self._host_mismatch()

    def check_host(self) -> None:
        self._host_request(self._routing_identity(), "check")

    def open_host(self, name: str, version: str) -> None:
        identity = self._routing_identity()
        result = self._host_request(identity, "open", name=name, version=version)
        self._host_library, self.host_id = identity, result["id"]

    def renew_host(self) -> None:
        self._host_request(self._host_library, "renew")

    def close_host(self) -> None:
        if self.host_id is not None:
            try:
                self._host_request(self._host_library, "close")
            except WriteError:
                pass  # A stopped daemon has no records, and a missed close expires.

    def boot(self, *, refresh: bool) -> str:
        """Let the CLI open the same verified role as a host, even before the first panel visit."""
        if self._routing_identity() is None:
            return self.call("memory_boot", {"refresh": refresh})
        try:
            self.open_host("EchoMemo CLI", package_version())
        except WriteError as error:
            if isinstance(error.__cause__, _EARLY_FAILURES):
                raise DaemonUnavailable("The connection failed before dispatch") from error
            raise
        try:
            return self.call("memory_boot", {"refresh": refresh}, host_required=True)
        finally:
            self.close_host()

    def call(self, tool: str, arguments: Mapping[str, object], *, host_required: bool = False,
             metadata: dict[str, str] | None = None) -> str | dict:
        identity = self._routing_identity()
        if host_required and self.host_id is None:
            raise self.host_unavailable()
        mismatch = self._host_mismatch if host_required else self._mismatch
        try:
            client = self.client if _safe_to_replay(tool, arguments) else self.writes
            if identity is None:
                # A fresh role can start locally only if the port is unused.
                client.get("/health")
                raise mismatch()
            headers = {_LIBRARY_HEADER: identity}
            payload = {"tool": tool, "arguments": arguments}
            if host_required:
                headers[_HOST_HEADER] = self.host_id
                payload["metadata"] = metadata
            response = client.post(_CALL, headers=headers, json=payload)
            if response.status_code in (404, 405) and "application/json" not in response.headers.get("content-type", ""):
                raise mismatch()
            result = response.json()
            if result == {"code": "daemon_unavailable"}:
                raise self.host_unavailable()
            if result == {"code": "daemon_mismatch"} or (
                response.status_code in (404, 405) and not (isinstance(result, dict) and "fingerprint" in result)
            ):
                raise mismatch()
            if not isinstance(result, dict) or result.get("fingerprint") != self.fingerprint:
                if response.status_code == 409:
                    raise mismatch()
                raise ValueError("Unrecognized daemon response")
            if response.is_error and isinstance(error := result.get("error"), dict):
                if isinstance(error.get("code"), str) and isinstance(error.get("message"), str):
                    details = {key: value for key, value in error.items() if key not in {"ok", "code", "message"}}
                    raise WriteError(error["code"], error["message"], **details)
            value = result.get("value")
            if not response.is_success or not isinstance(value, str if tool == "memory_boot" else dict):
                raise ValueError("Invalid daemon result")
        except _EARLY_FAILURES as error:
            raise DaemonUnavailable("The connection failed before dispatch") from error
        except (httpx.HTTPError, ValueError) as error:
            if _safe_to_replay(tool, arguments):
                raise DaemonUnavailable("The daemon did not return a complete response") from error
            if tool == "memory_recall":
                raise WriteError("delivery_unknown", "Vector request may already have reached the provider. "
                                 "Retry explicitly or use keyword search.") from error
            details = {"operation": tool}
            action = arguments.get("mode") if tool == "memory_write" else arguments.get("action")
            request_id = arguments.get("request_id")
            if action in {"create", "trash", "trash_restore"} and isinstance(request_id, str) and request_id.strip():
                raise WriteError("delivery_unknown", "未收到完整回执，操作可能已完成。重连后可用原请求号和完全相同的参数重试。",
                                 **details, request_id=request_id) from error
            if node_id := arguments.get("node_id"):
                details["id"] = node_id
            raise WriteError("delivery_unknown", "The daemon may have applied the change. Read the current state "
                             "or inspect recovery before issuing another change.", **details) from error
        if tool == "memory_read" and (owner := arguments.get("owner")) is not None:
            if (value.get("source"), value.get("owner")) != ("shared", owner):
                raise mismatch()
        return value
