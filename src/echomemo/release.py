"""Bind a packaged Windows application to its public main commit and version tag."""

import hashlib
import json
from pathlib import Path, PureWindowsPath
import re

from pydantic import BaseModel, ConfigDict, Field


BRANCH = b"refs/heads/main"
ASSET = "EchoMemo-windows-x64.json"
MAX_MANIFEST = 512 * 1024
FORMAT = 2
MANIFEST = "release.json"
SITE = "Lib/site-packages/"
VERSION = r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$"
DIGEST = r"^[a-f0-9]{64}$"


def archive_name(version: str) -> str:
    return f"EchoMemo-{version}-windows-x64-preview.zip"


class Release(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True,
                              ser_json_bytes="base64", val_json_bytes="base64")

    format: int = Field(ge=1)
    version: str = Field(pattern=VERSION, max_length=32)
    commit: str = Field(pattern=r"^[a-f0-9]{40}$")
    # A shallow Git baseline, the directory objects proving the paths, and wheel-only metadata.
    baseline: bytes
    trees: list[bytes] = Field(max_length=256)
    sources: list[str] = Field(max_length=4096)
    metadata: dict[str, bytes] = Field(max_length=32)
    notes: str = Field(max_length=2000)
    bootstrap: str = Field(pattern=DIGEST)
    runtime: str = Field(pattern=DIGEST)
    payload: str = Field(pattern=DIGEST)
    protocol: int
    index_format: int

    @property
    def tag(self) -> bytes:
        return f"refs/tags/v{self.version}".encode("ascii")

    @property
    def number(self):
        return tuple(map(int, self.version.split(".")))

    @property
    def compatibility(self):
        return self.format, self.bootstrap, self.runtime, self.protocol, self.index_format

    def encode(self) -> bytes:
        return (json.dumps(self.model_dump(mode="json"), sort_keys=True, ensure_ascii=False) + "\n").encode()

    @property
    def key(self) -> str:
        return digest(self.encode())

    @classmethod
    def parse(cls, data: bytes):
        if len(data) <= MAX_MANIFEST:
            try:
                item = cls.model_validate_json(data)
                if item.encode() == data:
                    return item
            except ValueError:
                pass
        raise ValueError("发行清单格式不受支持，请核对完整安装包。")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(hashes: dict[str, str]) -> str:
    return digest(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode())


def belongs_to_app(name: str, version: str) -> bool:
    return name.startswith((SITE + "echomemo/", SITE + f"echomemo-{version}.dist-info/", "share/echomemo/"))


def verify_payload(release: Release, files: dict[str, bytes]) -> None:
    """Only ordinary application files can come from Git. Never write a checkout over a runtime."""
    seen = set()
    for name in files:
        parts = name.split("/")
        if (not belongs_to_app(name, release.version) or name.casefold() in seen
                or any(not part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                       or part.casefold() in {".git", "__pycache__"}
                       or re.search(r'[\\:*?"<>|\x00-\x1f]', part) for part in parts)):
            raise ValueError("发行文件名不安全或重复。")
        seen.add(name.casefold())
    required = {SITE + "echomemo/portable.py", SITE + "echomemo/static/index.html",
                SITE + f"echomemo-{release.version}.dist-info/METADATA"}
    if (not required <= files.keys() or set(release.sources) | release.metadata.keys() != files.keys()
            or fingerprint({n: digest(b) for n, b in files.items()}) != release.payload):
        raise ValueError("程序文件不完整或有本地修改，已停止更新。")


def source_path(name: str) -> str:
    if name.startswith(SITE + "echomemo/"):
        return "src/" + name.removeprefix(SITE)
    if name.startswith("share/echomemo/"):
        return name.removeprefix("share/echomemo/")
    raise ValueError("无法映射应用文件到公开源码。")


def source_blob(tree, lookup, name):
    from dulwich.objects import Blob

    mode, oid = tree.lookup_path(lookup, name.encode("utf-8"))
    if mode not in (0o100644, 0o100755):
        raise ValueError("只能从 main 读取普通文件。")
    obj = lookup(oid)
    if not isinstance(obj, Blob):
        raise ValueError("无效的源码文件。")
    return obj.data


def seed(repo, release: Release, files: dict[str, bytes]) -> bytes:
    """Advertise the real installed commit. No Git checkout or private history is needed."""
    from dulwich.objects import Blob, Commit

    verify_payload(release, files)
    commit = Commit.from_string(release.baseline)
    if commit.id != release.commit.encode("ascii"):
        raise ValueError("已安装的版本与公开提交不一致。")
    repo.object_store.add_object(commit)
    for name in release.sources:
        repo.object_store.add_object(Blob.from_string(files[name]))
    repo.refs[BRANCH] = commit.id
    if commit.parents:
        repo.update_shallow({commit.id}, None)
    return commit.id


def read_release(repo, release: Release) -> dict[str, bytes]:
    """Use paths from the tagged tree only. Never check out tests, docs or repository settings."""
    from dulwich.objects import Commit, Tree

    commit = repo[release.commit.encode("ascii")]
    if not isinstance(commit, Commit) or commit.as_raw_string() != release.baseline:
        raise ValueError("发行清单与 Git 提交不符。")
    # Unchanged subtrees may not be in an incremental pack. Their IDs are checked by walking
    # from the actual commit's root. The release asset carries only the directories we need.
    trees = {}
    for raw in release.trees:
        tree = Tree.from_string(raw)
        trees[tree.id] = tree

    def lookup(oid):
        return trees[oid] if oid in trees else repo[oid]

    prefix = SITE + f"echomemo-{release.version}.dist-info/"
    if (any(not path.startswith(prefix) for path in release.metadata)
            or len(set(release.sources)) != len(release.sources)):
        raise ValueError("发行文件列表无效。")
    files = dict(release.metadata)
    root = lookup(commit.tree)
    for name in release.sources:
        files[name] = source_blob(root, lookup, source_path(name))
    verify_payload(release, files)
    return files
