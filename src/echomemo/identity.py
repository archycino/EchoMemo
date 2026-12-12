"""One effective configuration identity for daemon routing and Boot caching."""

from dataclasses import asdict, fields
from hashlib import sha256
import json
import os.path
from pathlib import Path

from .config import Config
from .modules import ModuleRegistry


# 摘要、链接和其他派生解析规则变更时，递增此版本以重建派生数据。
PARSE_VERSION = 7


def _path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _module_settings(modules: ModuleRegistry) -> dict:
    specs = {}
    for name, spec in modules.specs.items():
        values = {field.name: getattr(spec, field.name) for field in fields(spec)}
        values["status_weights"] = dict(spec.status_weights)
        specs[name] = values
    return specs


def parse_signature(config: Config, modules: ModuleRegistry) -> str:
    """Identify how the current engine derives index records from Markdown."""
    signature = {
        "parser": PARSE_VERSION,
        "vault": str(config.memory.vault_dir),
        "timezone": config.memory.timezone.key,
        "folder_prefixes": {name: policy.id_prefix for name, policy in config.folders.items()},
        "modules": _module_settings(modules),
    }
    return sha256(json.dumps(signature, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def settings_fingerprint(config: Config, modules: ModuleRegistry) -> str:
    """Hash the selected profile, effective settings, and storage locations."""
    memory = asdict(config.memory)
    vault = config.memory.vault_dir
    memory.update(memory_dir=_path_key(config.memory.memory_dir), vault_dir=None if vault is None else _path_key(vault),
                  timezone=config.memory.timezone.key)
    signature = {
        "parser": PARSE_VERSION,
        "environment": config.environment, "profile": config.profile, "config": _path_key(config.path),
        "database": _path_key(config.data_dir / "index.sqlite"), "memory": memory,
        "persona": asdict(config.persona), "modules": _module_settings(modules),
        "folders": {name: asdict(policy) for name, policy in config.folders.items()},
    }
    return sha256(json.dumps(signature, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
