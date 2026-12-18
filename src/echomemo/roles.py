"""One workbench per data root. Each connection stays pinned to one library."""

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Lock

from .config import Config, ConfigError, load_config, profile_config_path, validate_config_location
from .errors import IndexErrorState, WriteError
from .identity import settings_fingerprint
from .indexer import Indexer
from .installer import create_profile, publish_profile
from .modules import ModuleRegistry, load_modules
from .recovery import LibraryStateError, existing_library_id
from .role_registry import RoleRegistry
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
        self._listing = None

    def listing(self) -> tuple[Config, str]:
        """Cache display metadata only. Opening a host or service still checks the actual binding."""
        path = self.config.path
        files = (path, self.module_path or path.with_name("modules.toml"),
                 path.with_name(".echomemo-initialized"), self.config.data_dir / "index.sqlite")
        try:
            stamp = tuple(_stamp(file) for file in files)
        except OSError as error:
            raise WriteError("binding_unavailable", "Cannot verify the selected library.") from error
        cached = self._listing
        if cached is not None and cached[0] == stamp:
            return cached[1], cached[2]
        config, _, fingerprint = checked_settings(self.config, self.library_id, self.module_path)
        self._listing = stamp, config, fingerprint
        return config, fingerprint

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
    """Validate the libraries explicitly requested by a launcher, including older shortcuts."""
    first = configs[0]
    home = first.home
    routes = {}
    for config in configs:
        if home is None or config.home != home or config.server != first.server:
            raise ConfigError("All requested roles must use the same data root and listener")
        identity = existing_library_id(config.memory.memory_dir, config.role_key)
        if identity in routes:
            raise ConfigError("Duplicate library identity")
        routes[identity] = RoleSlot(config, identity)
    return routes


class RoleDirectory:
    """Load registered roles without starting their services or inspecting unrelated folders."""

    def __init__(self, initial: dict[str, RoleSlot]):
        self.initial = initial
        self.primary = next(iter(initial.values())).config
        self.home = self.primary.home
        self._slots = initial.copy()
        self._lock = Lock()
        self.registry = RoleRegistry(self.home) if self.home is not None else None
        self._registry_stamp = None
        self._members = {}
        if self.registry and not self.registry.path.exists():
            # Source installations have no Windows bind step. Their first workbench initializes the list.
            self.registry.install({key: slot.config.path for key, slot in initial.items()})
        for slot in self._slots.values():
            slot.live_index = self.live_index

    def live_index(self, identity):
        slot = self.get(identity)
        service = slot.service if slot else None
        return service.indexer if service else None

    def get(self, identity, *, discover=False):
        slot = self._slots.get(identity)
        if slot is None and discover:
            self.refresh(wanted=identity)
            slot = self._slots.get(identity)
        return slot

    def _remember(self, slot):
        slot.live_index = self.live_index
        with self._lock:
            self._slots.setdefault(slot.library_id, slot)

    def create(self, profile, **settings):
        if self.registry is None:
            raise ConfigError("请从已部署的工作台新建角色。")
        target = validate_config_location(profile_config_path(self.home, "profiles", profile))
        if target.parent.exists():
            raise ConfigError(f"角色目录已存在 {target.parent}。")
        server = load_config(self.primary.path, use_environment=False).server
        target.parent.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=target.parent.parent, prefix=".import-") as work:
            staged = create_profile(Path(work), "profiles", profile, server=server, **settings)
            config = load_config(staged)
            Indexer(config, load_modules(config))
            identity = existing_library_id(config.memory.memory_dir, config.role_key)
            # Never expose a new profile to other roles if registration itself fails.
            with self.registry.changing(identity, target):
                publish_profile(staged.parent, target.parent)
        config = load_config(target)
        self._remember(RoleSlot(config, identity))
        return config, identity

    def add(self, config, identity):
        if self.registry is None:
            raise ConfigError("请从已部署的工作台接入角色。")
        with self.registry.changing(identity, config.path):
            self._remember(RoleSlot(config, identity))

    @contextmanager
    def removing(self, identity):
        with self.registry.changing(identity, None) if self.registry else nullcontext():
            yield
            with self._lock:
                self._slots.pop(identity, None)

    def snapshot(self):
        with self._lock:
            return list(self._slots.items())

    def refresh(self, *, wanted=None):
        if self.registry is None:
            return
        with self._lock:
            stamp = _stamp(self.registry.path)
            if stamp != self._registry_stamp:
                self._members = self.registry.read()
                self._registry_stamp = stamp
            candidates = [(wanted, self._members.get(wanted))] if wanted else self._members.items()
            missing = [(key, path) for key, path in candidates if path and key not in self._slots]
        for identity, path in missing:
            try:
                slot = RoleSlot(load_config(path), identity)
                slot.listing()
            except (OSError, ValueError, WriteError):
                # A missing, damaged or replaced library cannot substitute for its registered ID.
                continue
            self._remember(slot)
