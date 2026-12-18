"""Build the Windows x64 preview from the current worktree."""

import argparse
import csv
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[1]
PYTHON_ARCHIVE = "cpython-3.12.13+20260602-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
PYTHON_URL = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/20260602/"
    + PYTHON_ARCHIVE.replace("+", "%2B")
)
PYTHON_SHA256 = "dbada31f91a4fff934dae85e7998d91f1e926135bd88ffed4921a337d5680f48"
SYSTEM_DLLS = ("vcruntime140.dll", "vcruntime140_1.dll")
VC_REDIST = re.compile(
    r"(?:vcruntime|msvcp|concrt|vcomp|mfc|vcamp|vccorlib)14.*\.dll|vc_?redist.*\.exe", re.IGNORECASE
)
PYTHON_NOTICES = (
    "bzip2", "expat", "hacl-star", "libffi", "liblzma", "libuuid", "mpdecimal", "openssl-3", "sqlite", "tcl",
    "tix", "zlib",
)
PRIVATE_FOLDERS = {".data", ".echomemo-backups", "backups", "profiles", "archives"}
PRIVATE_FILE = re.compile(
    r"config\.toml|.*\.local\.toml|\.env.*|\.echomemo.*|settings\.json|"
    r".*\.(?:sqlite3?|db)(?:-(?:wal|shm|journal)|\.bak)?|.*\.(?:log|jsonl)(?:[.-].*)?",
    re.IGNORECASE,
)
BUILD_ENV = {
    name: value
    for name, value in os.environ.items()
    if not name.startswith(("UV_", "PYTHON", "PIP_")) and name != "VIRTUAL_ENV"
}


def run(*args, cwd=ROOT, env=BUILD_ENV, **kwargs):
    return subprocess.run(args, cwd=cwd, env=env, check=True, **kwargs)


def sha256(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def python_archive(cache, offline):
    archive = cache / PYTHON_ARCHIVE
    if archive.is_file() and sha256(archive) == PYTHON_SHA256:
        return archive
    if offline:
        raise ValueError(f"Missing verified Python archive: {archive}")

    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=cache, suffix=".download", delete=False) as handle:
        download = Path(handle.name)
    try:
        print(f"Downloading {PYTHON_ARCHIVE}", flush=True)
        with urllib.request.urlopen(PYTHON_URL, timeout=120) as response, download.open("wb") as handle:
            shutil.copyfileobj(response, handle)
        if sha256(download) != PYTHON_SHA256:
            raise ValueError("Downloaded Python archive failed SHA-256 verification")
        download.replace(archive)
    finally:
        download.unlink(missing_ok=True)
    return archive


def extract_python(archive, runtime):
    def runtime_member(member, destination):
        parts = PurePosixPath(member.name).parts
        if not parts or parts[0] != "python" or not (member.isfile() or member.isdir()):
            raise ValueError(f"Unexpected entry in Python archive: {member.name}")
        if len(parts) == 1:
            return None
        relative = PurePosixPath(*parts[1:]).as_posix()
        # CPython and pywin32 use the machine's Microsoft VC++ redistributable.
        if relative.lower() in SYSTEM_DLLS:
            return None
        return tarfile.data_filter(member.replace(name=relative), destination)

    runtime.mkdir(parents=True)
    with tarfile.open(archive, "r:gz") as package:
        package.extractall(runtime, filter=runtime_member)


def copy_source(relative, stage):
    source = ROOT / relative
    if not source.is_file() or not source.resolve().is_relative_to(ROOT):
        raise ValueError(f"Invalid release source file: {relative}")
    destination = stage / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)


def copy_third_party_notices(lock, bundle):
    # The jieba sdist from PyPI omits the upstream notice.
    version, = (package["version"] for package in lock["package"] if package["name"] == "jieba")
    for name in ("README.md", f"jieba-{version}.LICENSE"):
        copy_source(Path("third_party") / name, bundle)
    # The standalone install-only archive drops the full archive's component notices.
    runtime_notices = Path("third_party") / PYTHON_ARCHIVE.removesuffix("-install_only_stripped.tar.gz")
    for component in PYTHON_NOTICES:
        copy_source(runtime_notices / f"LICENSE.{component}.txt", bundle)


def public_examples(root):
    """Use the same explicit file list as the source distribution."""
    names = set()
    for line in (root / "MANIFEST.in").read_text(encoding="utf-8").splitlines():
        if line.startswith("include examples/shawujing/"):
            pattern = line.removeprefix("include ")
            name = pattern.replace("?", " ")
            if list(root.glob(pattern)) != [root / name]:
                raise ValueError(f"Missing or ambiguous example file: {name}")
            names.add(name)
    if "examples/shawujing/settings.toml" not in names:
        raise ValueError("Missing the standard shawujing example")
    return names


def package_sources(package, patterns):
    paths = set(package.glob("*.py"))
    for pattern in patterns:
        paths.update(path for path in package.glob(pattern) if path.is_file())
    return {path.relative_to(package) for path in paths}


def stage_source(stage, setuptools):
    paths = ["pyproject.toml", "README.md", "LICENSE"]
    for files in setuptools["data-files"].values():
        paths.extend(files)

    package = ROOT / "src" / "echomemo"
    resources = package_sources(package, setuptools["package-data"]["echomemo"])
    paths.extend(package.relative_to(ROOT) / rel for rel in sorted(resources))
    for path in paths:
        copy_source(path, stage)


def ship_file(path, runtime):
    relative = path.relative_to(runtime)
    return (
        relative.parts[0] not in ("Scripts", "include", "libs")
        and "__pycache__" not in relative.parts
        and relative.name != "direct_url.json"
        and relative.suffix.lower() not in (".pyc", ".pdb")
    )


def prune_install_records(runtime):
    # uv entry-point launchers and direct_url.json record absolute build locations.
    site = runtime / "Lib" / "site-packages"
    for record in site.glob("*.dist-info/RECORD"):
        with record.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.reader(handle))
        kept = []
        for row in rows:
            path = (site / row[0]).resolve()
            if path.is_relative_to(runtime) and ship_file(path, runtime):
                kept.append(row)
        if kept != rows:
            with record.open("w", encoding="utf-8", newline="") as handle:
                csv.writer(handle).writerows(kept)


def verify_runtime(runtime, lock, version, setuptools):
    python = runtime / "python.exe"
    for filename in ("pythonw.exe", "LICENSE.txt"):
        if not (runtime / filename).is_file():
            raise ValueError(f"Python runtime omitted {filename}")
    license_path = runtime / "Lib" / "site-packages" / f"echomemo-{version}.dist-info/licenses/LICENSE"
    if license_path.read_bytes() != (ROOT / "LICENSE").read_bytes():
        raise ValueError("Installed EchoMemo license differs from source")
    for directory, sources in setuptools["data-files"].items():
        for source in sources:
            installed = runtime / directory / Path(source).name
            if installed.read_bytes() != (ROOT / source).read_bytes():
                raise ValueError(f"Installed resource differs from release source: {source}")

    source_package = ROOT / "src" / "echomemo"
    installed_package = runtime / "Lib" / "site-packages" / "echomemo"
    index = installed_package / "static" / "index.html"
    assets = re.findall(r'(?:src|href)="(?:/panel/|\./)?(assets/[^"]+)"', index.read_text(encoding="utf-8"))
    if not assets:
        raise ValueError("The workbench index does not refer to built assets; run npm run build in web")
    for asset in assets:
        if not (installed_package / "static" / asset).is_file():
            raise ValueError(f"Missing workbench asset: {asset}")
    expected = package_sources(source_package, setuptools["package-data"]["echomemo"])
    installed = {p.relative_to(installed_package) for p in installed_package.rglob("*")
                 if p.is_file() and ship_file(p, runtime)}
    if installed != expected:
        raise ValueError(f"Installed package file list differs from source: {sorted(installed ^ expected)}")
    for resource in expected:
        if (installed_package / resource).read_bytes() != (source_package / resource).read_bytes():
            raise ValueError(f"Installed resource differs from release source: {resource}")

    env = dict(BUILD_ENV, PATH="")
    check = """
import importlib.metadata, json, platform, shutil, sqlite3, sys, tkinter
from pathlib import Path
from zoneinfo import ZoneInfo
import fastapi, jieba, mcp, pydantic_core, win32api
from echomemo import cli, portable

assert sys.version_info[:3] == (3, 12, 13) and platform.machine().upper() == "AMD64"
assert Path(cli.__file__).is_relative_to(Path(sys.prefix))
with sqlite3.connect(":memory:") as database:
    database.execute("CREATE VIRTUAL TABLE verify_fts USING fts5(body)")
assert tkinter.Tcl().eval("info patchlevel")
ZoneInfo("Asia/Hong_Kong")
assert shutil.which("git") is None
print(json.dumps(sorted((item.name, item.version) for item in importlib.metadata.distributions())))
"""
    result = run(python, "-I", "-B", "-c", check, cwd=runtime, env=env, stdout=subprocess.PIPE, text=True)
    versions = {(package["name"], package["version"]) for package in lock["package"]}
    installed = json.loads(result.stdout)
    for name, release in installed:
        canonical_name = re.sub(r"[-_.]+", "-", name).lower()
        if (canonical_name, release) not in versions and canonical_name != "pip":
            raise ValueError(f"Unlocked installed package: {name}=={release}")
    if [release for name, release in installed if name == "echomemo"] != [version]:
        raise ValueError("Installed EchoMemo package has an unexpected version")
    print(f"Verified CPython, native modules, package data and {len(installed)} installed distributions", flush=True)


def check_entries(names, examples):
    for name in names:
        path = PurePosixPath(name.replace("\\", "/").lower())
        folders = set(path.parts[:-1])
        demo = path.parts[0] == "examples" or folders & {"memory", "vault"}
        if ((demo and name not in examples) or folders & PRIVATE_FOLDERS
                or PRIVATE_FILE.fullmatch(path.name) or path.as_posix() == "deployment/default.json"):
            raise ValueError(f"Unexpected release file: {name}")
    missing = set(examples).difference(names)
    if missing:
        raise ValueError(f"Missing public example files: {sorted(missing)}")


def write_bundle(bundle, runtime, archive, examples=()):
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as package:
        for path in sorted(bundle.rglob("*")):
            if not path.is_file():
                continue
            if path.is_relative_to(runtime) and not ship_file(path, runtime):
                continue
            # Catch new copies introduced by dependencies, including nested DLLs.
            if VC_REDIST.fullmatch(path.name):
                raise ValueError(f"Do not bundle Microsoft Visual C++ runtime files: {path.name}")
            package.write(path, path.relative_to(bundle).as_posix())
    with zipfile.ZipFile(archive) as package:
        check_entries(package.namelist(), examples)
        damaged = package.testzip()
        if damaged is not None:
            raise ValueError(f"Archive verification failed: {damaged}")


def add_release(archive, destination, version, public_repo, notes=""):
    """Bind the ZIP to an existing public main tag. Never create a commit or change a ref."""
    from dulwich.object_store import peel_sha
    from dulwich.objects import Tree
    from dulwich.repo import Repo
    from echomemo.daemon_control import PROTOCOL
    from echomemo.recovery import INDEX_FORMAT
    from echomemo.release import (BRANCH, FORMAT, MANIFEST, SITE, Release, belongs_to_app, digest,
                                  fingerprint, read_release, source_blob, source_path)

    native = ROOT / "scripts/windows_entry"
    inputs = [ROOT / "scripts/build_windows_entry.ps1", *native.glob("*.cs"),
              native / "EchoMemo.ico", native / "EchoMemo.manifest"]
    bootstrap = fingerprint({p.name: sha256(p) for p in inputs})
    tag = f"refs/tags/v{version}".encode("ascii")
    with Repo(str(public_repo)) as repo:
        if BRANCH not in repo.refs or tag not in repo.refs:
            raise ValueError(f"Expected public main and tag v{version}")
        _, commit = peel_sha(repo.object_store, repo.refs[tag])
        if commit.id != repo.refs[BRANCH]:
            raise ValueError(f"Tag v{version} must point at the public main tip for packaging")
        root = repo[commit.tree]
        for local in [*inputs, ROOT / "scripts/build_windows_bundle.py", ROOT / "pyproject.toml",
                      ROOT / "uv.lock", ROOT / "README.md", ROOT / "LICENSE", ROOT / "MANIFEST.in"]:
            name = local.relative_to(ROOT).as_posix()
            if source_blob(root, repo.__getitem__, name) != local.read_bytes():
                raise ValueError(f"Build input differs from tagged main: {name}")

        trees = {}

        def lookup(oid):
            obj = repo[oid]
            if isinstance(obj, Tree):
                trees[oid] = obj.as_raw_string()
            return obj

        with zipfile.ZipFile(archive, "a", compression=zipfile.ZIP_DEFLATED) as package:
            prefix = f"app/{version}/"
            files, runtime, metadata, sources = {}, {}, {}, []
            for name in package.namelist():
                if not name.startswith(prefix):
                    if name in ("LICENSE", "DEPLOY.md") or name.startswith(("examples/", "third_party/")):
                        if source_blob(root, repo.__getitem__, name) != package.read(name):
                            raise ValueError(f"Bundled resource differs from tagged main: {name}")
                    continue
                relative = name[len(prefix):]
                data = package.read(name)
                if not belongs_to_app(relative, version):
                    runtime[relative] = digest(data)
                    continue
                files[relative] = data
                if relative.startswith(SITE + f"echomemo-{version}.dist-info/"):
                    metadata[relative] = data
                else:
                    if source_blob(root, lookup, source_path(relative)) != data:
                        raise ValueError(f"Application differs from tagged main: {relative}")
                    sources.append(relative)

            release = Release(format=FORMAT, version=version, notes=notes, commit=commit.id.decode(),
                              baseline=commit.as_raw_string(), trees=list(trees.values()),
                              sources=sources, metadata=metadata, bootstrap=bootstrap, protocol=PROTOCOL,
                              index_format=INDEX_FORMAT, runtime=fingerprint(runtime),
                              payload=fingerprint({n: digest(b) for n, b in files.items()}))
            manifest = release.encode()
            if read_release(repo, Release.parse(manifest)) != files:
                raise ValueError("Tagged source cannot reproduce the packaged application")
            package.writestr(prefix + MANIFEST, manifest)
            package.writestr("deployment/entry.sha256", digest(package.read("EchoMemo.exe")))
            with destination.open("xb") as output:
                output.write(manifest)
            print(f"Public main v{version}: {release.commit} ({len(sources)} source files)", flush=True)


def build(output, cache, offline, public_repo=None, notes=""):
    from echomemo.release import ASSET, archive_name

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    version = project["project"]["version"]
    if not re.fullmatch(r"[0-9][a-zA-Z0-9._+-]*", version) or version.endswith("."):
        raise ValueError(f"Invalid deployment version name: {version}")
    name = archive_name(version)
    if notes and public_repo is None:
        raise ValueError("--release-note requires --public-repo")
    if any((output / item).exists() for item in (name, f"{name}.sha256", ASSET)):
        raise FileExistsError(f"A bundle or its checksum already exists in {output}. Choose a new output directory.")
    setuptools = project["tool"]["setuptools"]
    if not (ROOT / "src/echomemo/static/index.html").is_file():
        raise ValueError("Build the workbench with npm run build in web before packaging")
    examples = public_examples(ROOT)
    for filename in SYSTEM_DLLS:
        if not (Path(os.environ["SystemRoot"]) / "System32" / filename).is_file():
            raise ValueError(f"Install Microsoft Visual C++ v14 x64 on the build machine (missing {filename})")

    uv = ["uv", "--no-config", "--no-python-downloads"]
    if offline:
        uv.append("--offline")
    archive = python_archive(cache, offline)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="em-", dir=output) as temporary:
        stage = Path(temporary)
        bundle = stage / "bundle"
        deployment = bundle / "deployment"
        deployment.mkdir(parents=True)
        (deployment / "current.txt").write_bytes(f"{version}\n".encode("ascii"))
        icon = ROOT / "scripts/windows_entry/EchoMemo.ico"
        shutil.copyfile(icon, deployment / f"EchoMemo-light-{sha256(icon)[:12]}.ico")
        for filename in ("DEPLOY.md", "LICENSE"):
            copy_source(Path(filename), bundle)
        copy_third_party_notices(lock, bundle)
        for name_in_bundle in sorted(examples):
            copy_source(Path(name_in_bundle), bundle)
        runtime = bundle / "app" / version
        extract_python(archive, runtime)
        python = runtime / "python.exe"

        requirements = stage / "requirements.txt"
        run(*uv, "export", "--locked", "--no-dev", "--no-emit-project", "--no-header", "--quiet",
            "--output-file", requirements)
        run(*uv, "pip", "sync", "--python", python, "--break-system-packages", "--require-hashes", "--strict",
            "--link-mode", "copy", requirements, cwd=stage)

        source = stage / "source"
        wheel_dir = stage / "wheel"
        stage_source(source, setuptools)
        run(*uv, "build", "--wheel", "--python", python, "--out-dir", wheel_dir, cwd=source)
        wheel, = wheel_dir.glob("echomemo-*.whl")
        run(*uv, "pip", "install", "--python", python, "--break-system-packages", "--no-deps", "--link-mode",
            "copy", wheel, cwd=stage)
        run(*uv, "pip", "check", "--python", python, cwd=stage)
        verify_runtime(runtime, lock, version, setuptools)
        prune_install_records(runtime)

        run("powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            ROOT / "scripts/build_windows_entry.ps1", "-OutputPath", bundle / "EchoMemo.exe")
        result = stage / name
        write_bundle(bundle, runtime, result, examples)
        if public_repo is not None:
            add_release(result, stage / ASSET, version, public_repo, notes)
        else:
            print("Unlinked local preview. Software updates are disabled.", flush=True)
        checksum = stage / f"{name}.sha256"
        checksum.write_bytes(f"{sha256(result)}  {name}\n".encode("ascii"))
        # On Windows rename refuses to overwrite. The ZIP appears last, with its checksum ready.
        published_checksum = checksum.rename(output / checksum.name)
        try:
            if public_repo is not None:
                (stage / ASSET).rename(output / ASSET)
            result.rename(output / name)
        except OSError:
            published_checksum.unlink()
            raise
    print(output / name)


def main():
    sys.path.insert(0, str(ROOT / "src"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--cache-dir", type=Path, help="verified Python downloads (default: OUTPUT/.cache)")
    parser.add_argument("--offline", action="store_true", help="use the Python archive and uv package caches")
    parser.add_argument("--public-repo", type=Path,
                        help="approved public main with its vX.Y.Z tag (omit for an offline local preview)")
    parser.add_argument("--release-note", default="", help="public plain-text update description")
    args = parser.parse_args()
    if os.name != "nt" or platform.machine().upper() != "AMD64":
        parser.error("Windows x64 is required to build and verify this preview")
    output = args.output_dir.resolve()
    cache = args.cache_dir.resolve() if args.cache_dir else output / ".cache"
    try:
        build(output, cache, args.offline, args.public_repo, args.release_note)
    except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError, zipfile.BadZipFile) as error:
        parser.exit(1, f"Build failed: {error}\n")


if __name__ == "__main__":
    main()
