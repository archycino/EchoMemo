"""Load and validate the local EchoMemo configuration."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from ipaddress import ip_address
from math import isfinite
from os import environ, path as os_path
from pathlib import Path, PureWindowsPath
import re
import sysconfig
import tomllib
from types import MappingProxyType
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import upgrade_v8
from .models import Layer


TOPIC_FOLDER = "00_Topics"
DEFAULT_DETAIL_FOLDER = "03_Journal"
PROFILE_ENVIRONMENTS = ("profiles", "dev", "demo")
EXAMPLE_PROFILE = "shawujing"
CONFIG_NAME = "config.toml"
ROLE_LIST = ".echomemo-roles.json"
_PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_OPENING_FIELD = re.compile(r"\{(角色名|用户称呼)\}")
_ADDRESS_SENTENCE = "你称呼对方为「{用户称呼}」。"
_INVALID_PATH_CHAR = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class ConfigError(ValueError):
    """A configuration file could not be loaded or validated."""


def bundled_path(relative: str | Path) -> Path:
    """Resolve a resource from an installed wheel or the editable source tree."""
    package = Path(__file__).resolve().parent
    checkout = package.parents[1]
    if package == checkout / "src" / "echomemo" and (checkout / "pyproject.toml").is_file():
        return checkout / relative
    return Path(sysconfig.get_path("data")) / "share" / "echomemo" / relative


@dataclass(frozen=True, slots=True)
class FolderPolicy:
    id_prefix: str = "mem_"
    half_life_days: float | None = 90.0
    recency_amplitude: float = 0.25
    monthly_archive: bool = False
    protect_shrink: bool = False


_CUSTOM_FOLDER_POLICY = FolderPolicy()
_FOLDER_DEFAULTS = {
    TOPIC_FOLDER.casefold(): FolderPolicy(id_prefix="tpc_", half_life_days=None),
    "01_profiles": FolderPolicy(id_prefix="prf_", half_life_days=180.0, recency_amplitude=0.15),
    "02_notes": FolderPolicy(id_prefix="note_"),
    DEFAULT_DETAIL_FOLDER.casefold(): FolderPolicy(
        id_prefix="jnl_", half_life_days=30.0, recency_amplitude=0.60,
        monthly_archive=True, protect_shrink=True,
    ),
}


def default_folder_policy(folder: str) -> FolderPolicy:
    return _FOLDER_DEFAULTS.get(folder.casefold(), _CUSTOM_FOLDER_POLICY)


def folder_layer(folder: str) -> Layer:
    return "L_topic" if folder.casefold() == TOPIC_FOLDER.casefold() else "L_detail"


def is_valid_path_component(name: str) -> bool:
    """Apply Windows path rules consistently, including during offline parsing."""
    return (
        isinstance(name, str) and bool(name) and not name.startswith(".")
        and not name.endswith((" ", ".")) and not _INVALID_PATH_CHAR.search(name)
        and not PureWindowsPath(name).is_reserved()
    )


def is_valid_memory_path(rel_path: str | Path) -> bool:
    """Check a relative Markdown path lexically before accessing the filesystem."""
    parts = str(rel_path).replace("\\", "/").split("/")
    return len(parts) >= 2 and parts[-1].lower().endswith(".md") and all(map(is_valid_path_component, parts))


@dataclass(frozen=True, slots=True)
class MemoryConfig:
    memory_dir: Path
    vault_dir: Path | None
    timezone: ZoneInfo
    core_order_ids: tuple[str, ...]
    top_k_active_topics: int
    recent_window_days: int
    max_recent_items: int
    include_detail_titles: bool = False


@dataclass(frozen=True, slots=True)
class PersonaConfig:
    self_name: str = "助手"
    user_label: str = "用户"
    wrapper_tag: str = "inner_memory"
    opening_note: str | None = None
    overview_heading: str = "主题与当前态势"
    overview_intro: str = "需要核对具体内容时，可以检索或按标识精读。"
    folded_topics_prefix: str = "其他主题"
    recent_heading: str = "近期记忆"
    pinned_details_heading: str = "常驻细则与备忘"

    @property
    def address(self) -> str:
        # The default label means no preferred form of address.
        return "" if self.user_label == "用户" else self.user_label

    @property
    def opening_template(self) -> str:
        if self.opening_note is not None:
            return self.opening_note
        return "你是「{角色名}」。" + _ADDRESS_SENTENCE + "\n以下是你的记忆。"

    @property
    def opening(self) -> str:
        template = self.opening_template
        if not self.address:
            template = template.replace(_ADDRESS_SENTENCE, "")
        values = {"角色名": self.self_name, "用户称呼": self.address}
        return _OPENING_FIELD.sub(lambda match: values[match[1]], template)


@dataclass(frozen=True, slots=True)
class ServerConfig:
    host: str
    port: int


@dataclass(frozen=True, slots=True)
class Config:
    path: Path
    environment: str
    profile: str
    data_dir: Path
    memory: MemoryConfig
    persona: PersonaConfig
    server: ServerConfig
    folders: Mapping[str, FolderPolicy] = field(default_factory=lambda: MappingProxyType({}))

    @property
    def role_key(self) -> str:
        """Stable journal identity. Display names can change independently."""
        return f"{self.environment}/{self.profile}"

    @property
    def home(self) -> Path | None:
        """A registered library can live in a custom subdirectory of its data root."""
        root = self.path.parent.parent.parent
        if self.path == profile_config_path(root, self.environment, self.profile):
            return root
        return next((parent for parent in self.path.parent.parents if (parent / ROLE_LIST).is_file()), None)

    def folder_policy(self, folder: str) -> FolderPolicy:
        return self.folders.get(folder.casefold(), default_folder_policy(folder))


def read_toml(path: Path) -> dict:
    try:
        with path.open("rb") as stream:
            return tomllib.load(stream)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"{path}: {error}") from error


def table(value: object, key: str) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f"{key} must be a table")
    return value


def nonempty_string(value: object, key: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{key} must be a nonempty string")
    return value


def string_list(value: object, key: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ConfigError(f"{key} must be a list of strings")
    return tuple(nonempty_string(item, key) for item in value)


def integer(value: object, key: str, minimum: int, maximum: int | None = None) -> int:
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise ConfigError(f"{key} must be an integer {bounds}")
    return value


def number(value: object, key: str, *, positive: bool = False) -> float:
    if type(value) not in (int, float) or value < 0 or (positive and value == 0):
        raise ConfigError(f"{key} must be a {'positive' if positive else 'nonnegative'} number")
    try:
        result = float(value)
    except OverflowError as error:
        raise ConfigError(f"{key} must be finite") from error
    if not isfinite(result):
        raise ConfigError(f"{key} must be finite")
    return result


def _check_keys(values: Mapping[str, object], allowed: Iterable[str], section: str = "") -> None:
    unknown = sorted(values.keys() - set(allowed))
    if unknown:
        names = ", ".join(f"{section}.{key}" if section else key for key in unknown)
        raise ConfigError(f"Unknown configuration fields: {names}. Compare with config.example.toml "
                          "and rename or remove obsolete settings.")


def _folder_policies(entries: dict) -> Mapping[str, FolderPolicy]:
    policies = {}
    for folder, entry in entries.items():
        key = f"folders.{folder}"
        folded = folder.casefold()
        if not is_valid_path_component(folder):
            raise ConfigError(f"{key} is not a valid top-level memory folder")
        if folded in policies:
            raise ConfigError(f"{key} duplicates another folder policy")
        values = table(entry, key).copy()
        _check_keys(values, FolderPolicy.__dataclass_fields__, key)
        if "id_prefix" in values:
            prefix = nonempty_string(values["id_prefix"], f"{key}.id_prefix")
            if not re.fullmatch(r"[\w][\w.-]*", prefix):
                raise ConfigError(f"{key}.id_prefix must use letters, digits, underscores, dots or hyphens")
        if "half_life_days" in values:
            values["half_life_days"] = number(values["half_life_days"], f"{key}.half_life_days", positive=True)
        if "recency_amplitude" in values:
            values["recency_amplitude"] = number(values["recency_amplitude"], f"{key}.recency_amplitude")
        for flag in ("monthly_archive", "protect_shrink"):
            if flag in values and type(values[flag]) is not bool:
                raise ConfigError(f"{key}.{flag} must be a boolean")
        policies[folded] = replace(default_folder_policy(folder), **values)
    return MappingProxyType(policies)


def profile_name(value: object) -> str:
    name = nonempty_string(value, "profile.name")
    if not _PROFILE_NAME.fullmatch(name) or not is_valid_path_component(name):
        raise ConfigError("profile.name must be a portable name of 1–64 ASCII letters, digits, underscores or hyphens")
    return name


def profile_environment(value: object) -> str:
    if not isinstance(value, str) or value not in PROFILE_ENVIRONMENTS:
        raise ConfigError(f"profile.environment must be one of {', '.join(PROFILE_ENVIRONMENTS)}")
    return value


def profile_config_path(home: Path, environment: str, profile: str) -> Path:
    return Path(home) / profile_environment(environment) / profile_name(profile) / CONFIG_NAME


def select_config_path(
    config: Path | None = None, *,
    home: Path | None = None, environment: str | None = None, profile: str | None = None,
) -> Path:
    """Select a library explicitly. Never infer one from the working directory."""
    selection = (home, environment, profile)
    if any(value is not None for value in selection):
        if config is not None or home is None or environment is None or profile is None:
            raise ConfigError("Use either --config or all of --home, --env and --profile")
        return profile_config_path(home, environment, profile)
    if config is not None:
        return config
    if configured := environ.get("ECHOMEMO_CONFIG"):
        return Path(configured)
    raise ConfigError("Select a role with --config, ECHOMEMO_CONFIG or --home/--env/--profile")


def _unlinked_path(path: Path) -> Path:
    absolute = Path(os_path.abspath(path))
    try:
        resolved = absolute.resolve()
    except (OSError, RuntimeError) as error:
        raise ConfigError(f"Cannot resolve the role path: {absolute}") from error
    if absolute.is_symlink() or absolute.is_junction() or resolved != absolute:
        raise ConfigError(f"A role path cannot be a link or use a linked parent: {absolute}")
    return absolute


def _looks_like_role(root: Path) -> bool:
    # A parent project or home directory may have an unrelated config.toml.
    return (root / CONFIG_NAME).is_file() and (
        (root / "Memory").is_dir() or (root / ".echomemo-initialized").exists()
    )


def validate_config_location(path: Path) -> Path:
    """Each role occupies one directory and cannot be nested inside another."""
    path = _unlinked_path(path)
    if os_path.normcase(path.name) != os_path.normcase(CONFIG_NAME):
        raise ConfigError(f"A role configuration must be named {CONFIG_NAME}: {path}")
    if path.parent.name.casefold() in {"memory", ".data"}:
        raise ConfigError(f"A role cannot occupy a reserved directory: {path.parent}")
    for parent in path.parent.parents:
        if _looks_like_role(parent):
            raise ConfigError(f"A role directory cannot be nested inside another library: {path.parent}")
    return path


def _role_directory(path: Path) -> Path:
    path = _unlinked_path(path)
    if path.exists() and not path.is_dir():
        raise ConfigError(f"Role path must be a directory: {path}")
    return path


def _relative_path(value: object, root: Path, key: str) -> Path:
    path = root / nonempty_string(value, key)
    try:
        return path.resolve()
    except (OSError, RuntimeError) as error:
        raise ConfigError(f"Cannot resolve {key}: {path}") from error


def _inside_role_storage(path: Path) -> bool:
    if _looks_like_role(path):
        return True
    return any(
        part.name.casefold() in {"memory", ".data"} and (part.parent / CONFIG_NAME).is_file()
        for part in (path, *path.parents)
    )


def role_paths(root: Path, role_environment: str, vault_setting: str | None) -> tuple[Path, Path, Path | None]:
    memory_dir = _role_directory(root / "Memory")
    data_dir = _role_directory(root / ".data")
    vault_dir = _relative_path(vault_setting, root, "memory.vault_dir") if vault_setting is not None else None
    if vault_dir is not None:
        if role_environment != "profiles" and not vault_dir.is_relative_to(root):
            raise ConfigError("Development and demo vaults must be inside their role directory")
        if any(vault_dir.is_relative_to(writable) or writable.is_relative_to(vault_dir)
               for writable in (memory_dir, data_dir)):
            raise ConfigError("The external notes directory must be separate from Memory and .data")
        if _inside_role_storage(vault_dir):
            raise ConfigError("The external notes directory cannot be another role's root or runtime storage")
        if not vault_dir.is_dir():
            raise ConfigError(f"Directory unavailable: {vault_dir}")
    return memory_dir, data_dir, vault_dir


def role_timezone(value: str) -> ZoneInfo:
    name = nonempty_string(value, "memory.timezone")
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ConfigError("memory.timezone 需要有效的 IANA 时区名，例如 Asia/Shanghai 或 UTC。") from error


def load_config(path: str | Path, *, use_environment: bool = True) -> Config:
    """Load settings and validate the selected role's writable boundaries."""
    path = validate_config_location(Path(path))
    settings = read_toml(path)
    _check_keys(settings, {"profile", "memory", "persona", "server", "folders"})
    role = table(settings.get("profile"), "profile (set environment and name)")
    _check_keys(role, {"environment", "name"}, "profile")
    role_environment = profile_environment(role.get("environment"))
    name = profile_name(role.get("name"))
    memory = table(settings.get("memory", {}), "memory")
    if not isinstance(memory.get("include_detail_titles", False), bool):
        raise ConfigError("memory.include_detail_titles must be true or false")
    persona = table(settings.get("persona", {}), "persona")
    upgrade_v8.read_persona(persona)
    server = table(settings.get("server", {}), "server")
    _check_keys(memory, set(MemoryConfig.__dataclass_fields__) - {"memory_dir"}, "memory")
    _check_keys(persona, PersonaConfig.__dataclass_fields__, "persona")
    _check_keys(server, {"host", "port"}, "server")

    environment = environ if use_environment else {}
    memory_dir, data_dir, vault_dir = role_paths(path.parent, role_environment, memory.get("vault_dir"))
    timezone = role_timezone(memory.get("timezone", "UTC"))

    core_ids = string_list(memory.get("core_order_ids", []), "memory.core_order_ids")
    if len(set(core_ids)) != len(core_ids):
        raise ConfigError("memory.core_order_ids must contain unique IDs")

    persona_config = PersonaConfig(**{
        name: nonempty_string(value, f"persona.{name}") for name, value in persona.items()
    })
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", persona_config.wrapper_tag):
        raise ConfigError("persona.wrapper_tag must be a valid tag name")

    host = nonempty_string(server.get("host", "127.0.0.1"), "server.host")
    try:
        loopback = ip_address(host).is_loopback
    except ValueError as error:
        raise ConfigError("server.host must be a loopback IP address") from error
    if not loopback:
        raise ConfigError("server.host must be a loopback IP address")

    port = server.get("port", 9726)
    if (override := environment.get("ECHOMEMO_PORT")) is not None:
        try:
            port = int(override)
        except ValueError as error:
            raise ConfigError("ECHOMEMO_PORT must be an integer between 1 and 65535") from error

    return Config(
        path=path,
        environment=role_environment,
        profile=name,
        data_dir=data_dir,
        memory=MemoryConfig(
            memory_dir=memory_dir,
            vault_dir=vault_dir,
            timezone=timezone,
            core_order_ids=core_ids,
            top_k_active_topics=integer(memory.get("top_k_active_topics", 8), "memory.top_k_active_topics", 0),
            recent_window_days=integer(memory.get("recent_window_days", 30), "memory.recent_window_days", 1),
            max_recent_items=integer(memory.get("max_recent_items", 8), "memory.max_recent_items", 0),
            include_detail_titles=memory.get("include_detail_titles", False),
        ),
        persona=persona_config,
        server=ServerConfig(host=host, port=integer(port, "server.port", 1, 65535)),
        folders=_folder_policies(table(settings.get("folders", {}), "folders")),
    )
