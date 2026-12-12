"""Prepare read-verified corpora and disposable profiles for the benchmark scripts."""

from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath

from echomemo.config import is_valid_memory_path


PROJECT = Path(__file__).resolve().parents[1]
MODULES = PROJECT / "modules.toml"
CONFIG = '[profile]\nenvironment = "dev"\nname = "benchmark"\n'


def candidate_manifest(stage: Path) -> tuple[bytes, list[dict]]:
    raw = (stage / "manifest.json").read_bytes()
    return raw, json.loads(raw)["entries"]


def candidate_files(stage: Path, entries: list[dict]):
    """Read exactly the files named by the manifest and verify the bytes before use."""
    root = stage.resolve(strict=True) / "staged"
    if root.resolve(strict=True) != root:
        raise ValueError("The staged directory must be a real directory inside the corpus")
    seen = set()
    for row in entries:
        relative = row["target_path"]
        path = root / relative
        if (
            not is_valid_memory_path(relative)
            or relative != PurePosixPath(relative).as_posix()
            or "\\" in relative
            or relative.casefold() in seen
            or path.resolve(strict=True) != path
            or not path.is_file()
        ):
            raise ValueError(f"Unexpected path in the corpus manifest: {relative}")
        seen.add(relative.casefold())
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != row["file_sha256"]:
            raise ValueError(f"Corpus bytes differ from the manifest: {relative}")
        yield row, raw


def prepare_candidate(stage: Path, workspace: Path, *, port: int | None = None) -> Path:
    _, entries = candidate_manifest(stage)
    memory = workspace / "Memory"
    memory.mkdir()
    for row, raw in candidate_files(stage, entries):
        path = memory / row["target_path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    settings = CONFIG if port is None else CONFIG + f"\n[server]\nport = {port}\n"
    config = workspace / "config.toml"
    config.write_text(settings, encoding="utf-8")
    return config


def disposable_environment(root: Path) -> dict[str, str]:
    """Give subprocesses a temporary user directory and no inherited client configuration."""
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "PATH") if key in os.environ}
    env.update(
        HOME=str(root), USERPROFILE=str(root), LOCALAPPDATA=str(root / "local"), APPDATA=str(root / "roaming"),
        PROGRAMDATA=str(root / "program-data"), TEMP=str(root), TMP=str(root),
        XDG_CONFIG_HOME=str(root / "xdg-config"), XDG_DATA_HOME=str(root / "xdg-data"),
        XDG_STATE_HOME=str(root / "xdg-state"), XDG_CACHE_HOME=str(root / "xdg-cache"),
    )
    return env
