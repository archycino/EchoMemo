"""Explicit fixed-role routes. A chat never selects a library through tool arguments."""

from collections.abc import Iterator
from contextlib import contextmanager
import sqlite3
from threading import Lock

from .config import Config, ConfigError, load_config, profile_config_path
from .errors import IndexErrorState, WriteError
from .identity import settings_fingerprint
from .modules import ModuleRegistry, load_modules
from .recovery import LibraryStateError, existing_library_id
from .service import EchoMemoService


def checked_settings(original: Config, library_id: str, module_path=None) -> tuple[Config, ModuleRegistry, str]:
    """Reopen the selected path, including in explicit offline sessions. Never follow a replacement."""
    try:
        current = load_config(original.path)
        if (current.role_key != original.role_key or current.server != original.server
                or current.memory.vault_dir != original.memory.vault_dir):
            raise ConfigError("Role, listener or vault changed. Check the selection and restart.")
        if existing_library_id(current.memory.memory_dir, current.role_key) != library_id:
            raise LibraryStateError("Library changed. Check the selection and reconnect.")
        modules = load_modules(current, module_path)
        return current, modules, settings_fingerprint(current, modules)
    except (ConfigError, LibraryStateError, IndexErrorState, OSError, sqlite3.Error) as error:
        raise WriteError("binding_unavailable", f"Cannot verify the selected library. {error}") from error


def verify_binding(config: Config, modules: ModuleRegistry, library_id: str | None) -> None:
    """A long-lived client must reconnect before using changed settings, even offline."""
    if library_id is None:
        return
    _, _, current = checked_settings(config, library_id)
    if current != settings_fingerprint(config, modules):
        raise WriteError("binding_unavailable", "Settings changed. Check the profile and reconnect.")


def _stamp(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_mtime_ns, info.st_size


class RoleSlot:
    """One service per configured role. Reload only when its settings change."""

    def __init__(self, config: Config, library_id: str, module_path=None):
        self.config = config
        self.library_id = library_id
        self.module_path = module_path
        self.lock = Lock()
        self.service = None
        self.retired = False
        self.live_index = None
        self.stamp = self.fingerprint = None

    @contextmanager
    def acquire(self, fingerprint: str) -> Iterator[EchoMemoService | None]:
        with self.lock:
            if self.retired:
                yield None
                return
            try:
                files = self.config.path, self.module_path or self.config.path.with_name("modules.toml")
                stamp = tuple(_stamp(p) for p in files)
                if self.service is None or stamp != self.stamp:
                    config, modules, actual = checked_settings(self.config, self.library_id, self.module_path)
                    if actual != fingerprint:
                        yield None
                        return
                    previous = self.service
                    self.service = EchoMemoService(config, modules, watch=True, shared_enabled=True,
                                                  library_id=self.library_id, live_index=self.live_index)
                    self.service.vector_request = self._vector_request
                    self.stamp, self.fingerprint = stamp, actual
                    if previous is not None:
                        previous.close()
                elif existing_library_id(self.config.memory.memory_dir, self.config.role_key) != self.library_id:
                    yield None
                    return
            except (OSError, ValueError, sqlite3.Error, IndexErrorState) as error:
                raise WriteError("binding_unavailable", "Check the selected library and reconnect.") from error
            yield self.service if fingerprint == self.fingerprint else None

    @contextmanager
    def _vector_request(self):
        # acquire() owns the slot. Only the independent query embedding may run
        # outside it. Revalidate even on failure before recording a provider error.
        service = self.service
        self.lock.release()
        try:
            yield
        finally:
            self.lock.acquire()
            if self.retired or self.service is not service:
                raise WriteError("binding_unavailable", "角色已关闭或重载，请重新查询。")
            _, _, current = checked_settings(self.config, self.library_id, self.module_path)
            if current != self.fingerprint:
                raise WriteError("binding_unavailable", "角色配置已变化，请重新连接。")

    def close(self):
        with self.lock:
            if self.service is not None:
                self.service.close()
                self.service = None


def fixed_routes(configs: list[Config]) -> dict[str, RoleSlot]:
    """Only explicitly listed siblings may share a listener. Never scan a home directory."""
    first = configs[0]
    home = first.path.parent.parent.parent
    routes = {}
    names = set()
    for config in configs:
        expected = profile_config_path(home, first.environment, config.profile)
        if config.path != expected or config.environment != first.environment or config.server != first.server:
            raise ConfigError("All roles must use HOME/ENV/PROFILE/config.toml under one home, environment and listener")
        identity = existing_library_id(config.memory.memory_dir, config.role_key)
        if identity in routes or config.profile.casefold() in names:
            raise ConfigError("Duplicate profile or library identity")
        names.add(config.profile.casefold())
        routes[identity] = RoleSlot(config, identity)
    return routes
