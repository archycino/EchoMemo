"""Read Git only within the selected independent worktree."""
import os
from pathlib import Path
import subprocess


def _git(root: Path, *args: str) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1")
    return subprocess.run(
        ["git", "--no-pager", "--literal-pathspecs", "-c", "core.fsmonitor=false",
         "-c", "core.quotePath=false", *args], cwd=root, env=env, capture_output=True,
        # The MCP reader may already be waiting on stdin. Git never needs that pipe.
        stdin=subprocess.DEVNULL, check=True, timeout=8,
    ).stdout


def independent(root: Path) -> bool:
    if not (root / ".git").exists():
        return False
    top = _git(root, "rev-parse", "--show-toplevel").decode().rstrip("\r\n")
    return Path(top).resolve() == root.resolve()
