"""Read one role's independent Memory worktree without staging or refreshing its index."""
from pathlib import Path
import subprocess

from .config import is_valid_memory_path
from .errors import WriteError
from .git_worktree import _git, independent


def review(root: Path, path: str | None) -> dict:
    unavailable = {"available": False, "entries": []}
    try:
        if not independent(root):
            return unavailable
        raw = _git(root, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all",
                   "--ignore-submodules=all", "--", ".")
        entries = {}
        for item in raw.decode().split("\0"):
            name = item[3:]
            if not is_valid_memory_path(name):
                continue
            # A staged deletion can coexist with a new untracked file at the same path.
            entries[name] = "D?" if name in entries and {entries[name], item[:2]} == {"D ", "??"} else item[:2]
        if path is None:
            return {"available": True, "entries": [{"path": p, "status": s} for p, s in sorted(entries.items())]}
        if path not in entries:
            raise WriteError("conflict", "变更列表已更新，请刷新后重新选择。")
        file = root / path
        if file.resolve() != root.resolve() / path or file.is_symlink():
            raise WriteError("invalid_arguments", "不预览链接文件。")
        status = entries[path]
        parts = []
        if status[1] == "?":
            if not file.is_file():
                raise WriteError("conflict", "文件已变化，请刷新后重新选择。")
            with file.open("rb") as stream:
                data = stream.read(2_000_001)
            if len(data) > 2_000_000:
                raise WriteError("invalid_arguments", "文件超过 2 MB，请在本地查看。")
            parts.append({"kind": "new", "text": data.decode("utf-8-sig")})
        for kind, flag, state in (("staged", ["--cached"], status[0]), ("working", [], status[1])):
            if state in " ?":
                continue
            diff = _git(root, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
                        *flag, "--", path)
            if len(diff) > 2_000_000:
                raise WriteError("invalid_arguments", "差异超过 2 MB，请在本地查看。")
            parts.append({"kind": kind, "text": diff.decode("utf-8", errors="replace")})
        return {"parts": parts}
    except WriteError:
        raise
    except (OSError, subprocess.SubprocessError, UnicodeError, RuntimeError) as exc:
        raise WriteError("invalid_arguments", "无法读取本地变更，请检查 Git、记忆仓和文件编码后刷新。") from exc


def inspect(writer, path):
    from .share_scope import digest

    result = review(writer.root, path)
    if path is None:
        return result
    if "parts" not in result:
        raise WriteError("conflict", "无法读取这份 Git 差异，请刷新。")
    version = digest([path, result["parts"]])
    with writer.read_snapshot() as db:
        seen = db.execute("SELECT 1 FROM git_reviewed WHERE version=?", (version,)).fetchone()
    return dict(result, token=version, reviewed=bool(seen))


def mark(writer, path, version, reviewed):
    from contextlib import closing

    if inspect(writer, path)["token"] != version:
        raise WriteError("conflict", "Git 差异已变化，请重新查看。")
    with writer._change(), closing(writer.store.connect()) as db:
        db.execute("INSERT OR IGNORE INTO git_reviewed VALUES (?)" if reviewed
                   else "DELETE FROM git_reviewed WHERE version=?", (version,))
    return {"ok": True}
