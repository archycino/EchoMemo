"""Windows releases only. Fetch data into a scratch repo and stage a complete immutable version."""

from dataclasses import dataclass
from collections.abc import Callable
import json
import os
import re
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

from .daemon_control import package_version
from .release import (ASSET, BRANCH, FORMAT, MANIFEST, MAX_MANIFEST, SITE, VERSION, Release,
                      archive_name, belongs_to_app, digest, fingerprint, read_release, seed, verify_payload)


_REPOSITORY = "archycino/echomemo"
_REMOTE = f"/{_REPOSITORY}.git"
_API = f"https://api.github.com/repos/{_REPOSITORY}"
_GITHUB = "https://github.com/"
_INCOMPATIBLE = "新版需要更换运行环境、启动器或数据格式，请按发行说明使用完整安装包。"


class FullPackageRequired(ValueError):
    def __init__(self, release: Release):
        super().__init__(_INCOMPATIBLE)
        self.release = release


def _plain(path: Path) -> bool:
    info = path.lstat()
    return (not stat.S_ISLNK(info.st_mode)
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


@dataclass(frozen=True)
class Installation:
    root: Path
    release: Release

    @property
    def deployment(self) -> Path:
        return self.root / "deployment"

    @property
    def current(self) -> Path:
        return self.root / "app" / self.release.version

    def require_current(self):
        if installed() != self:
            raise ValueError("当前程序已变化或属于开发环境，已停止更新。")


def installed() -> Installation | None:
    """Match the actual interpreter AND module to the active Windows bundle, never a caller-supplied path."""
    if os.name != "nt" or os.environ.get("ECHOMEMO_RELEASE") != "windows-x64":
        return None
    root = Path(os.environ.get("ECHOMEMO_BUNDLE_ROOT", ""))
    if not root.is_absolute() or any(os.path.lexists(root / n) for n in (".git", "src", ".venv", "pyproject.toml")):
        return None
    try:
        deploy = root / "deployment"
        pointer = deploy / "current.txt"
        version = package_version()
        runtime = root / "app" / version
        module = runtime / SITE / "echomemo" / "updates.py"
        exe = Path(sys.executable)
        if (exe != runtime / "python.exe" or Path(__file__) != module or root.resolve() != root
                or exe.resolve() != exe or module.resolve() != module):
            return None
        if not all(_plain(p) for p in (root, deploy, pointer, root / "app", runtime, runtime / MANIFEST,
                                       deploy / "entry.sha256", root / "EchoMemo.exe")):
            return None
        if pointer.read_text("ascii").strip() != version:
            return None
        release = Release.parse((runtime / MANIFEST).read_bytes())
        if release.version == version and release.format == FORMAT:
            return Installation(root, release)
    except (ValueError, OSError):
        pass
    return None


def _download(url: str, limit: int) -> bytes:
    import httpx

    try:
        with httpx.stream("GET", url, timeout=20, follow_redirects=True,
                          headers={"Cache-Control": "no-cache", "User-Agent": "EchoMemo-Windows"}) as response:
            if response.status_code == 404:
                raise ValueError("尚未发布正式更新或缺少发行文件，请稍后再试。")
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes(16384):
                data.extend(chunk)
                if len(data) > limit:
                    raise ValueError("发行信息过大，已停止更新。")
            return bytes(data)
    except httpx.HTTPError as exc:
        raise ValueError("暂时无法连接 GitHub，请检查网络后重试。") from exc


def _github(path: str) -> dict:
    try:
        obj = json.loads(_download(_API + path, 4 * 1024 * 1024))
    except json.JSONDecodeError as exc:
        raise ValueError("GitHub 返回了无效的发行信息。") from exc
    if not isinstance(obj, dict):
        raise ValueError("GitHub 返回了无效的发行信息。")
    return obj


def check(installation: Installation) -> Release | None:
    installation.require_current()
    latest = _github("/releases/latest")
    tag = latest.get("tag_name")
    if (latest.get("draft") is not False or latest.get("prerelease") is not False
            or not isinstance(tag, str) or len(tag) > 33 or not tag.startswith("v")
            or not re.fullmatch(VERSION, tag[1:])):
        raise ValueError("没有可用的正式版本。")
    if tuple(map(int, tag[1:].split("."))) <= installation.release.number:
        return None
    assets = latest.get("assets")
    uploaded = {}
    if isinstance(assets, list):
        for asset in assets:
            if isinstance(asset, dict) and asset.get("state") == "uploaded" and isinstance(asset.get("name"), str):
                uploaded[asset["name"]] = asset
    archive = archive_name(tag[1:])
    if not {ASSET, archive, archive + ".sha256"} <= uploaded.keys():
        raise ValueError("该版本的完整包、校验文件或增量更新清单尚未就绪。")
    data = _download(f"{_GITHUB}{_REPOSITORY}/releases/download/{tag}/{ASSET}", MAX_MANIFEST)
    checksum = uploaded[ASSET].get("digest")
    if checksum and checksum != "sha256:" + digest(data):
        raise ValueError("发行清单校验失败，请稍后重试。")
    release = Release.parse(data)
    if tag != "v" + release.version:
        raise ValueError("发行标签与安装包版本不一致。")
    return newer(installation.release, release)


def newer(old: Release, candidate: Release) -> Release | None:
    if candidate.number <= old.number:
        return None
    if old.compatibility != candidate.compatibility:
        raise FullPackageRequired(candidate)
    return candidate


def _source():
    from dulwich.client import HttpGitClient
    from dulwich.config import ConfigDict

    # The local baseline includes application blobs only. Never accept thin deltas against
    # unrelated public files that the installed ZIP intentionally omits.
    return HttpGitClient(_GITHUB, config=ConfigDict(), timeout=45, quiet=True, thin_packs=False), _REMOTE


def _require_main(commit: bytes, main: bytes) -> None:
    if main == commit:
        return
    # main may have advanced since publication. Only fetch the approved tag, never that tip.
    if not re.fullmatch(rb"[0-9a-f]{40}", main):
        raise ValueError("无效的 main 分支。")
    comparison = _github(f"/compare/{commit.decode()}...{main.decode()}?per_page=1")
    base = comparison.get("merge_base_commit")
    if (comparison.get("status") != "ahead" or not isinstance(base, dict)
            or base.get("sha") != commit.decode()):
        raise ValueError("发行标签不在公开 main 分支上，已停止更新。")


def fetch(directory: Path, old: Release, files: dict[str, bytes], expected: Release) -> dict[str, bytes]:
    from dulwich.graph import can_fast_forward
    from dulwich.object_store import peel_sha
    from dulwich.repo import Repo

    def want(refs, depth=None):
        if not refs.get(BRANCH) or not refs.get(expected.tag):
            raise ValueError("找不到公开 main 分支或正式版本标签。")
        return [refs[expected.tag]]

    with Repo.init_bare(str(directory), mkdir=True, default_branch=b"main") as repo:
        base = seed(repo, old, files)
        client, path = _source()
        try:
            result = client.fetch(path, repo, ref_prefix=[BRANCH, expected.tag], determine_wants=want)
            _, tagged = peel_sha(repo.object_store, result.refs[expected.tag])
            if tagged.id != expected.commit.encode("ascii"):
                raise ValueError("发行内容已变化，请重新检查更新。")
            _require_main(tagged.id, result.refs[BRANCH])
            if not can_fast_forward(repo, base, tagged.id):
                raise ValueError("发行历史与本机不一致，请使用完整安装包。")
            return read_release(repo, expected)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("获取发行文件失败，请核对网络或重新检查更新。") from exc


def _walk(root: Path, folder: Path | None = None):
    # On Windows scandir already supplies attributes. Avoid a separate stat per runtime file.
    with os.scandir(folder or root) as entries:
        for entry in entries:
            info = entry.stat(follow_symlinks=False)
            if (stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise ValueError("程序目录中有链接，已停止更新。")
            path = Path(entry.path)
            if stat.S_ISDIR(info.st_mode):
                if entry.name != "__pycache__":
                    yield from _walk(root, path)
            elif stat.S_ISREG(info.st_mode):
                yield path.relative_to(root).as_posix(), path
            else:
                raise ValueError("程序目录中有无效的文件，已停止更新。")


def _snapshot(path: Path, release: Release, copy_to: Path | None = None) -> dict[str, bytes]:
    payload, runtime = {}, {}
    if Release.parse((path / MANIFEST).read_bytes()) != release:
        raise ValueError("本地清单已变化。")
    for name, source in _walk(path):
        if name == MANIFEST:
            continue
        data = source.read_bytes()
        if belongs_to_app(name, release.version):
            payload[name] = data
        else:
            runtime[name] = digest(data)
            if copy_to is not None:
                _write_new(copy_to / name, data)
    if fingerprint(runtime) != release.runtime:
        raise ValueError("运行环境有新增、缺失或修改的文件，已停止更新。")
    verify_payload(release, payload)
    return payload


def _write_new(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.write(data)


def _probe(runtime: Path, version: str) -> None:
    # Do not bind a role, load private data, open a browser or claim a port.
    code = ("import sys, echomemo.portable, echomemo.panel, dulwich; "
            "from echomemo.daemon_control import package_version; "
            "sys.exit(package_version()!=sys.argv[1])")
    result = subprocess.run([str(runtime / "python.exe"), "-I", "-B", "-X", "utf8", "-c", code, version],
                            cwd=runtime, stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError("新版程序启动检查失败，当前版本未切换。")


def prepare(installation: Installation, target: Release, *, progress: Callable[[str], None] | None = None) -> Path:
    installation.require_current()
    old = installation.release
    if not newer(old, target):
        raise ValueError("当前已是最新版本。")
    if (installation.deployment / "entry.sha256").read_text("ascii") != digest(
            (installation.root / "EchoMemo.exe").read_bytes()):
        raise ValueError("启动器已变化，请核对安装目录。")
    app = installation.current.parent
    destination = app / target.version
    with tempfile.TemporaryDirectory(prefix=".update-", dir=app) as scratch:
        stage = Path(scratch) / "candidate"
        stage.mkdir()
        staged = os.path.lexists(destination)
        files = _snapshot(installation.current, old, copy_to=None if staged else stage)
        installation.require_current()
        if staged:
            # An earlier interrupted switch may already have staged this exact release.
            if not _plain(destination) or not destination.is_dir():
                raise ValueError("新版目录已被占用。")
            _snapshot(destination, target)
        # Even after an interrupted switch, the tag must still belong to public main.
        if progress:
            progress("正在从 GitHub 获取正式版本的变更。")
        payload = fetch(Path(scratch) / "objects.git", old, files, target)
        if progress:
            progress("正在核对新版程序和运行环境。")
        if not staged:
            for name, data in payload.items():
                _write_new(stage / name, data)
            _write_new(stage / MANIFEST, target.encode())
            _snapshot(stage, target)
            installation.require_current()
            stage.rename(destination)  # Windows refuses to replace an existing directory.
        _probe(destination, target.version)
    return destination
