"""Local vector settings and safe failure reasons."""
from hashlib import sha256
import json
import os
from pathlib import Path

from .recovery import existing_library_id


class Unavailable(Exception):
    """Only fixed, non-sensitive reasons may reach the caller."""


def directory(config, identity=None):
    root = config.memory.memory_dir
    identity = identity or existing_library_id(root, config.role_key)
    key = sha256((identity + str(root.resolve())).encode()).hexdigest()
    default = Path.home() / ("AppData/Local" if os.name == "nt" else ".local/state")
    base = Path(os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_STATE_HOME", ""))
    return (base if base.is_absolute() else default) / "echomemo" / "vectors" / key


def settings(folder):
    try:
        state = json.loads((folder / "settings.json").read_text("utf8"))
        if (not isinstance(state, dict) or type(state.get("enabled")) is not bool
                or any(not isinstance(state.get(k), str) for k in ("revision", "url", "model", "prefix", "secret", "error"))
                or len(state["revision"]) != 32 or set(state["revision"]) - set("0123456789abcdef")):
            raise ValueError("invalid local settings")
        return state
    except FileNotFoundError:
        return dict(enabled=False, revision="", url="", model="", prefix="", secret="", error="")
    except (ValueError, OSError):
        raise Unavailable("无法读取向量设置。") from None
