"""Configuration-driven registry for open L_topic module types."""

from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
import os.path
from pathlib import Path
import tomllib
from types import MappingProxyType

from .config import Config, ConfigError, bundled_path, integer, nonempty_string, number, read_toml, string_list, table


STATUS_LABELS = {"active": "活跃", "paused": "已暂停", "completed": "已完成", "archived": "已归档"}
LIFECYCLE_STATUSES = tuple(STATUS_LABELS)


@dataclass(frozen=True, slots=True)
class ModuleSpec:
    type_id: str
    label: str
    dynamic_headings: tuple[str, ...]
    snapshot_max_chars: int
    topic_half_life_days: float
    child_half_life_days: float
    status_weights: Mapping[str, float]
    template_sections: tuple[str, ...]
    dream_guide: str
    future_dates: bool = False


def _make_spec(type_id: str, values: dict, general: dict) -> ModuleSpec:
    key = f"modules.{type_id}"
    unknown = values.keys() - (ModuleSpec.__dataclass_fields__.keys() - {"type_id"})
    if unknown:
        raise ConfigError(f"{key} has unknown fields: {', '.join(sorted(unknown))}")

    fields = {**general, **values}
    weights = {
        **table(general.get("status_weights", {}), "modules.general.status_weights"),
        **table(values.get("status_weights", {}), f"{key}.status_weights"),
    }
    if weights.keys() != set(LIFECYCLE_STATUSES):
        raise ConfigError(f"{key}.status_weights must define active, paused, completed and archived")

    future_dates = fields.get("future_dates", False)
    if type(future_dates) is not bool:
        raise ConfigError(f"{key}.future_dates must be a boolean")

    headings = string_list(fields.get("dynamic_headings"), f"{key}.dynamic_headings")
    if not headings or len(set(headings)) != len(headings):
        raise ConfigError(f"{key}.dynamic_headings must contain unique headings")
    return ModuleSpec(
        type_id=type_id,
        label=nonempty_string(values.get("label", type_id), f"{key}.label"),
        dynamic_headings=headings,
        snapshot_max_chars=integer(fields.get("snapshot_max_chars"), f"{key}.snapshot_max_chars", 1),
        topic_half_life_days=number(fields.get("topic_half_life_days"), f"{key}.topic_half_life_days", positive=True),
        child_half_life_days=number(fields.get("child_half_life_days"), f"{key}.child_half_life_days"),
        status_weights=MappingProxyType({
            status: number(weights[status], f"{key}.status_weights.{status}")
            for status in LIFECYCLE_STATUSES
        }),
        template_sections=string_list(fields.get("template_sections"), f"{key}.template_sections"),
        dream_guide=nonempty_string(fields.get("dream_guide"), f"{key}.dream_guide"),
        future_dates=future_dates,
    )


class ModuleRegistry:
    """Load module specs and resolve unknown types through the general default."""

    def __init__(self, specs: Mapping[str, ModuleSpec]):
        if "general" not in specs:
            raise ConfigError("modules.general must be configured")
        self.specs = MappingProxyType(dict(specs))

    @classmethod
    def load(cls, path: str | Path = "modules.toml") -> "ModuleRegistry":
        return cls._from_entries(_read_entries(Path(path)))

    @classmethod
    def _from_entries(cls, entries: dict) -> "ModuleRegistry":
        general = table(entries.get("general"), "modules.general")
        specs = {"general": _make_spec("general", general, {})}
        for type_id, values in entries.items():
            if type_id == "general":
                continue
            nonempty_string(type_id, "module type ID")
            specs[type_id] = _make_spec(type_id, table(values, f"modules.{type_id}"), general)
        return cls(specs)

    def get(self, type_id: str) -> ModuleSpec:
        return self.specs.get(type_id, self.specs["general"])


def _read_entries(path: Path) -> dict:
    return table(read_toml(path).get("modules"), "modules")


@lru_cache(maxsize=1)
def _bundled_entries(contents: bytes) -> dict:
    # Cache only shipped defaults. Key by bytes so edits with identical timestamps
    # are visible. Per-role overrides replace whole entries in a fresh outer dict.
    return table(tomllib.loads(contents.decode("utf-8")).get("modules"), "modules")


def load_modules(config: Config, path: Path | None = None) -> ModuleRegistry:
    """Overlay a role's module settings on the bundled registry."""
    defaults = bundled_path("modules.toml")
    try:
        entries = _bundled_entries(defaults.read_bytes()).copy()
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"{defaults}: {error}") from error
    local = config.path.with_name("modules.toml")
    if path is None and not local.exists() and not local.is_symlink():
        return ModuleRegistry._from_entries(entries)
    source = Path(os.path.abspath(path or local))
    if source.is_symlink() or source.is_junction() or source.resolve() != source:
        raise ConfigError(f"The module settings path cannot use links: {source}")
    if source == defaults:
        return ModuleRegistry._from_entries(entries)
    for type_id, raw in _read_entries(source).items():
        key = f"modules.{type_id}"
        base = table(entries.get(type_id, {}), key)
        updates = table(raw, key)
        merged = {**base, **updates}
        if "status_weights" in updates:
            merged["status_weights"] = {
                **table(base.get("status_weights", {}), f"{key}.status_weights"),
                **table(updates["status_weights"], f"{key}.status_weights"),
            }
        entries[type_id] = merged
    return ModuleRegistry._from_entries(entries)
