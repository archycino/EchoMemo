"""The Git client and the publisher share the exact same installed baseline."""

import json
import os
from pathlib import Path
import runpy
import sys
from threading import Event
from time import monotonic
import zipfile

from dulwich.client import LocalGitClient
from dulwich.index import commit_tree
from dulwich.objects import Blob, Commit, Tag
from dulwich.repo import Repo
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from echomemo import portable, update_control as control, updates
from echomemo.config import load_config
from echomemo.daemon import create_daemon_app
from echomemo.daemon_control import Control, WorkerProcess
from echomemo.modules import load_modules
from echomemo.launcher import _Launcher
from echomemo.release import (ASSET, BRANCH, MANIFEST, SITE, Release, digest, fingerprint,
                              read_release, source_path, verify_payload)


build = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/build_windows_bundle.py"))
worker = WorkerProcess(12345, "123456")


def publish(tmp_path, version, previous=None, *, annotated=False, mismatch=False):
    archive = tmp_path / (version + ".zip")
    destination = tmp_path / (version + ".json")
    public = previous or tmp_path / (version + ".git")
    prefix = f"app/{version}/"
    sources = {
        SITE + "echomemo/portable.py": b"test",
        SITE + "echomemo/updates.py": b"test",
        SITE + "echomemo/static/index.html": f"Echo {version}".encode(),
        SITE + f"echomemo/static/bundle-{version}.js": b"new",
        "share/echomemo/guide.md": b"unchanged",
    }
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("EchoMemo.exe", b"stand-in")
        package.writestr("deployment/current.txt", version + "\n")
        package.writestr(prefix + "python.exe", b"runtime")
        for name, data in sources.items():
            package.writestr(prefix + name, data)
        package.writestr(prefix + SITE + f"echomemo-{version}.dist-info/METADATA", f"Version: {version}\n")

    root = build["ROOT"]
    inputs = ["scripts/build_windows_entry.ps1", "scripts/build_windows_bundle.py", "pyproject.toml",
              "uv.lock", "MANIFEST.in", "README.md", "LICENSE"]
    local = {n: (root / n).read_bytes() for n in inputs}
    native = root / "scripts/windows_entry"
    for file in native.iterdir():
        if file.suffix in (".cs", ".ico", ".manifest"):
            local[file.relative_to(root).as_posix()] = file.read_bytes()
    local.update({source_path(name): data for name, data in sources.items()})
    local["tests/not-for-installation.py"] = b"unrelated"
    if mismatch:
        local["src/echomemo/portable.py"] = b"another build"
    with (Repo(str(public)) if previous else Repo.init_bare(str(public), mkdir=True, default_branch=b"main")) as repo:
        items = []
        for name, data in local.items():
            blob = Blob.from_string(data)
            repo.object_store.add_object(blob)
            items.append((name.encode(), blob.id, 0o100644))
        commit = Commit()
        commit.tree = commit_tree(repo.object_store, items)
        commit.author = commit.committer = b"Test <test@example.invalid>"
        commit.author_time = commit.commit_time = 1700000000 + int(version.split(".")[-1])
        commit.author_timezone = commit.commit_timezone = 0
        commit.parents = [repo.refs[BRANCH]] if previous else []
        commit.message = f"Public source {version}\n".encode()
        repo.object_store.add_object(commit)
        repo.refs[BRANCH] = commit.id
        ref = f"refs/tags/v{version}".encode()
        if annotated:
            tag = Tag()
            tag.name = ref.split(b"/")[-1]
            tag.object = (Commit, commit.id)
            tag.tagger, tag.tag_time, tag.tag_timezone = commit.author, commit.author_time, 0
            tag.message = b"Public release\n"
            repo.object_store.add_object(tag)
            repo.refs[ref] = tag.id
        else:
            repo.refs[ref] = commit.id
        before = repo.get_refs()

    build["add_release"](archive, destination, version, public, "试用版说明")
    release = Release.parse(destination.read_bytes())
    with Repo(str(public)) as repo, zipfile.ZipFile(archive) as package:
        assert release.encode() == package.read(prefix + MANIFEST)
        files = read_release(repo, release)
        assert "python.exe" not in files and "EchoMemo.exe" not in files
        assert repo.get_refs() == before
        assert set(n for n in before if n.startswith(b"refs/heads/")) == {b"refs/heads/main"}
    return archive, public, release


@pytest.fixture
def channel(tmp_path, monkeypatch):
    first = publish(tmp_path, "0.5.8")
    second = publish(tmp_path, "0.5.9", first[1])
    third = publish(tmp_path, "0.5.10", second[1], annotated=True)
    monkeypatch.setattr(updates, "_source", lambda: (LocalGitClient(), str(third[1])))
    return first, second, third


def unpack(tmp_path, package):
    root = tmp_path / "Program"
    with zipfile.ZipFile(package[0]) as z:
        z.extractall(root)
    (root / "deployment/default.json").write_text('{"config":"local"}')
    return updates.Installation(root.resolve(), package[2])


@pytest.mark.parametrize("step", [0, 1])
def test_fetch_reconstructs_exact_new_build_without_editing_old(tmp_path, channel, monkeypatch, step):
    active = unpack(tmp_path, channel[step])
    monkeypatch.setattr(updates, "installed", lambda: active)
    probes = []
    monkeypatch.setattr(updates, "_probe", lambda *args: probes.append(args))
    old = {p: p.read_bytes() for p in active.root.rglob("*") if p.is_file()}
    target = channel[-1][2]
    new = updates.prepare(active, target)
    assert probes == [(new, "0.5.10")]
    with zipfile.ZipFile(channel[-1][0]) as z:
        assert {p.relative_to(active.root).as_posix(): p.read_bytes() for p in new.rglob("*") if p.is_file()} == {
            name: z.read(name) for name in z.namelist() if name.startswith("app/")}
    assert all(p.read_bytes() == data for p, data in old.items())
    assert not list(new.parent.glob(".update-*"))
    assert not (active.root / ".git").exists()


@pytest.mark.parametrize("extra", ["python.exe", SITE + "echomemo/portable.py", "new-file.txt", "release.json"])
def test_local_edit_stops_before_git(tmp_path, channel, monkeypatch, extra):
    active = unpack(tmp_path, channel[0])
    monkeypatch.setattr(updates, "installed", lambda: active)
    monkeypatch.setattr(updates, "_source", lambda: pytest.fail("unexpected Git request"))
    modified = active.current / extra
    modified.write_bytes(b"local edits")
    with pytest.raises(ValueError):
        updates.prepare(active, channel[2][2])
    assert modified.read_bytes() == b"local edits"
    assert not (active.current.parent / "0.5.10").exists()


def test_target_must_match_confirmation_and_be_compatible(tmp_path, channel, monkeypatch):
    active = unpack(tmp_path, channel[0])
    monkeypatch.setattr(updates, "installed", lambda: active)
    with Repo(str(channel[1][1])) as repo:
        repo.refs[channel[1][2].tag] = repo.refs[BRANCH]
    with pytest.raises(ValueError, match="发行内容已变化"):
        updates.prepare(active, channel[1][2])
    assert not (active.current.parent / "0.5.9").exists()
    for key, value in [("runtime", "a" * 64), ("index_format", 0), ("bootstrap", "b" * 64), ("protocol", 0)]:
        with pytest.raises(ValueError, match="完整安装包"):
            updates.newer(active.release, channel[-1][2].model_copy(update={key: value}))
    assert not updates.newer(channel[2][2], channel[1][2])
    assert not updates.newer(active.release, active.release)
    with pytest.raises(ValueError):
        Release.parse(active.release.encode().replace(b"0.5.8", b"../xx"))


def test_release_rejects_unsafe_names_even_with_matching_hash(tmp_path):
    _, location, release = publish(tmp_path, "0.5.9")
    with Repo(str(location)) as repo:
        files = read_release(repo, release)
    for name in ["deployment/current.txt", SITE + "echomemo/../../foo", SITE + "echomemo/static/CON.js",
                 SITE + "echomemo/a:b", SITE + "echomemo/PORTABLE.py", SITE + "echomemo/a\\b"]:
        extra = {**files, name: b"more"}
        changed = release.model_copy(update={"payload": fingerprint({k: digest(v) for k, v in extra.items()})})
        with pytest.raises(ValueError, match="文件名"):
            verify_payload(changed, extra)


def test_source_never_offers_update_or_contacts_git(tmp_path, monkeypatch):
    active = unpack(tmp_path, publish(tmp_path, "0.5.8"))
    monkeypatch.setenv("ECHOMEMO_BUNDLE_ROOT", str(active.root))
    monkeypatch.setenv("ECHOMEMO_RELEASE", "windows-x64")
    assert updates.installed() is None  # Root alone cannot turn a source interpreter into a release.
    monkeypatch.setattr(updates, "_source", lambda: pytest.fail("source must stay offline"))
    with pytest.raises(ValueError, match="开发环境"):
        updates.check(active)
    with pytest.raises(ValueError, match="开发环境"):
        updates.prepare(active, active.release)
    app = FastAPI()
    assert control.attach(app, (tmp_path / "config.toml", worker)) is None
    with TestClient(app) as client:
        assert client.post("/update/status").json() == {"enabled": False}
        for action in ("check", "apply"):
            assert client.post("/update/" + action, json={}).status_code == 404
    assert not (active.deployment / "update.lock").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows release path checks")
@pytest.mark.parametrize("marker", [".git", ".venv", "src", "pyproject.toml"])
def test_development_markers_override_a_valid_release(tmp_path, monkeypatch, marker):
    active = unpack(tmp_path, publish(tmp_path, "0.5.8"))
    monkeypatch.setenv("ECHOMEMO_BUNDLE_ROOT", str(active.root))
    monkeypatch.setattr(sys, "executable", str(active.current / "python.exe"))
    monkeypatch.setattr(updates, "__file__", str(active.current / SITE / "echomemo/updates.py"))
    monkeypatch.setattr(updates, "package_version", lambda: active.release.version)
    monkeypatch.delenv("ECHOMEMO_RELEASE", raising=False)
    assert updates.installed() is None
    monkeypatch.setenv("ECHOMEMO_RELEASE", "windows-x64")
    assert updates.installed() == active
    (active.root / marker).touch()
    assert updates.installed() is None


@pytest.mark.parametrize("fail", [True, False])
def test_switch_and_failed_restart_restore_pointer(tmp_path, channel, monkeypatch, fail):
    active = unpack(tmp_path, channel[0])
    pointer = active.deployment / "current.txt"
    binding = (tmp_path / "config.toml", "a" * 32)
    monkeypatch.setattr(portable, "_startup_binding", lambda: binding)
    monkeypatch.setattr(updates, "installed", lambda: active)
    calls = []
    monkeypatch.setattr(_Launcher, "stop_for_update", lambda self, primary, expected: calls.append((primary, expected)))
    def start(root):
        calls.append(pointer.read_text().strip())
        if fail and len(calls) == 2:
            raise OSError("failed")
    monkeypatch.setattr(control, "_start", start)
    if fail:
        with pytest.raises(ValueError, match="已恢复"):
            control.activate(active, "0.5.10", worker, binding)
        assert pointer.read_text().strip() == "0.5.8"
        assert calls[-1] == "0.5.8"
    else:
        control.activate(active, "0.5.10", worker, binding)
        assert pointer.read_text().strip() == "0.5.10"
    assert calls[:2] == [(binding[1], worker), "0.5.10"]
    assert json.loads((active.deployment / "default.json").read_bytes()) == {"config": "local"}


def test_update_worker_refuses_moved_selection_before_download(tmp_path, channel, monkeypatch):
    active = unpack(tmp_path, channel[0])
    monkeypatch.setattr(control, "installed", lambda: active)
    monkeypatch.setattr(portable, "_startup_binding", lambda: (tmp_path / "config.toml", "a" * 32))
    monkeypatch.setattr(control, "check", lambda deployment: channel[2][2])
    monkeypatch.setattr(control, "prepare", lambda *a: pytest.fail("already superseded"))
    control._record(active, "job", "preparing", "")
    assert control.run("job", channel[1][2].key, worker) == 1
    assert control._status(active)["phase"] == "error"


def test_interrupted_fetch_discards_only_scratch(tmp_path, channel, monkeypatch):
    active = unpack(tmp_path, channel[0])
    monkeypatch.setattr(updates, "installed", lambda: active)
    baseline = {p: p.read_bytes() for p in active.root.rglob("*") if p.is_file()}

    class Broken:
        def fetch(self, path, repo, **kwargs):
            raise ConnectionError("interrupted")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(updates, "_source", lambda: (Broken(), "/main"))
        with pytest.raises(ValueError, match="获取发行文件失败"):
            updates.prepare(active, channel[2][2])
    assert {p: p.read_bytes() for p in active.root.rglob("*") if p.is_file()} == baseline
    assert not list(active.current.parent.glob(".update-*"))
    monkeypatch.setattr(updates, "_probe", lambda *args: None)
    assert updates.prepare(active, channel[2][2]).is_dir()


def test_no_downgrade_even_if_remote_history_changes(tmp_path, channel, monkeypatch):
    active = unpack(tmp_path, channel[0])
    wrong = publish(tmp_path, "0.5.11")
    monkeypatch.setattr(updates, "installed", lambda: active)
    monkeypatch.setattr(updates, "_source", lambda: (LocalGitClient(), str(wrong[1])))
    with pytest.raises(ValueError, match="发行历史"):
        updates.prepare(active, wrong[2])
    assert (active.deployment / "current.txt").read_text().strip() == active.release.version


def test_default_worker_only_accepts_exact_confirmation_shape(tmp_path, channel, monkeypatch):
    active = unpack(tmp_path, channel[0])
    config = tmp_path / "demo.toml"
    monkeypatch.setattr(control, "installed", lambda: active)
    monkeypatch.setattr(portable, "_startup_binding", lambda: (config, "c" * 32))
    checks, actions = [], []

    def check(install):
        checks.append(install)
        return channel[2][2]

    def schedule(install, caller, key):
        actions.append((install, caller, key))
        return {"phase": "preparing"}

    monkeypatch.setattr(control, "check", check)
    monkeypatch.setattr(control, "_schedule", schedule)
    app = FastAPI()
    control.attach(app, (config, worker))
    with TestClient(app) as client:
        assert client.post("/update/status").json()["current"] == "0.5.8"
        assert not checks
        answer = client.post("/update/check").json()
        assert answer["version"] == "0.5.10" and checks == [active]
        assert not actions
        for body in ({}, {"key": "bad"}, {"key": answer["key"], "path": "Program"}):
            assert client.post("/update/apply", json=body).status_code == 422
        assert not actions
        assert client.post("/update/apply", json={"key": answer["key"]}).status_code == 200
        assert actions == [(active, worker, channel[-1][2].key)]


def test_worker_change_refuses_shutdown(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.touch()
    launcher = _Launcher(config)
    launcher.directory = tmp_path
    launcher.commands = tmp_path / "command.lock"

    class Other:
        stopping = False

        def inspect(self):
            return WorkerProcess(worker.pid, "999"), []

    monkeypatch.setattr(launcher, "_instance", lambda pinned: Other())
    monkeypatch.setattr(launcher, "_stop", lambda pinned: pytest.fail("replaced worker"))
    with pytest.raises(ValueError, match="已经更换"):
        launcher.stop_for_update("a" * 32, worker)


def test_builder_requires_same_tagged_public_source(tmp_path):
    with pytest.raises(ValueError, match="differs from tagged main"):
        publish(tmp_path, "0.5.8", mismatch=True)
    assert not (tmp_path / "0.5.8.json").exists()
    assert not (tmp_path / "release.git").exists()


def test_builder_rejects_wrong_tag_and_missing_tag(tmp_path, channel):
    _, public, old = channel[0]
    with pytest.raises(ValueError, match="main tip"):
        build["add_release"](channel[0][0], tmp_path / "invalid.json", old.version, public)
    with pytest.raises(ValueError, match="Expected public main"):
        build["add_release"](channel[0][0], tmp_path / "missing.json", "9.9.9", public)


def test_latest_release_requires_published_zip_and_matching_manifest(tmp_path, channel, monkeypatch):
    active = unpack(tmp_path, channel[0])
    target = channel[1][2]
    monkeypatch.setattr(updates, "installed", lambda: active)
    asset = {"name": ASSET, "state": "uploaded", "digest": "sha256:" + target.key}
    archive = "EchoMemo-0.5.9-windows-x64-preview.zip"
    assets = [asset, {"name": archive, "state": "uploaded"}, {"name": archive + ".sha256", "state": "uploaded"}]
    latest = {"tag_name": "v0.5.9", "draft": False, "prerelease": False, "assets": assets}
    requests = []

    def download(url, limit):
        requests.append(url)
        if url == updates._API + "/releases/latest":
            return json.dumps(latest).encode()
        assert url == "https://github.com/archycino/echomemo/releases/download/v0.5.9/" + ASSET
        return target.encode()

    monkeypatch.setattr(updates, "_download", download)
    assert updates.check(active) == target
    for key, invalid in [("draft", True), ("prerelease", True), ("tag_name", "main"),
                         ("assets", assets[1:]), ("assets", assets[::2]), ("assets", assets[:2]),
                         ("assets", [*assets[:2], dict(assets[2], state="starter")])]:
        with monkeypatch.context() as test:
            test.setitem(latest, key, invalid)
            with pytest.raises(ValueError):
                updates.check(active)
    assert len(requests) == 9
    asset["digest"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="校验失败"):
        updates.check(active)
    latest["tag_name"] = "v0.5.8"
    assert updates.check(active) is None


def test_main_may_advance_but_never_installs_untagged_tip(tmp_path, channel, monkeypatch):
    active = unpack(tmp_path, channel[0])
    target, head = channel[1][2], channel[2][2]
    monkeypatch.setattr(updates, "installed", lambda: active)
    monkeypatch.setattr(updates, "_probe", lambda *args: None)

    def compare(path):
        assert path == f"/compare/{target.commit}...{head.commit}?per_page=1"
        return {"status": "ahead", "merge_base_commit": {"sha": target.commit}}

    monkeypatch.setattr(updates, "_github", compare)
    new = updates.prepare(active, target)
    assert (new / SITE / "echomemo/static/index.html").read_bytes() == b"Echo 0.5.9"
    assert not (new.parent / "0.5.10").exists()


def test_tag_outside_main_cannot_be_installed(tmp_path, channel, monkeypatch):
    active = unpack(tmp_path, channel[0])
    monkeypatch.setattr(updates, "installed", lambda: active)
    monkeypatch.setattr(updates, "_github", lambda _: {"status": "diverged"})
    with pytest.raises(ValueError, match="main"):
        updates.prepare(active, channel[1][2])
    assert not (active.current.parent / "0.5.9").exists()


def _daemon(config, *, managed=True):
    origin = "http://127.0.0.1:9726"
    instance = Control("secret", lambda: None, worker) if managed else None
    app = create_daemon_app(config, load_modules(config), control=instance)
    return TestClient(app, base_url=origin, headers={"origin": origin, "x-echomemo-panel": "1"})


def _wait_for_discovery(client):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        status = client.post("/panel/update/status").json()
        if not status.get("checking"):
            return status
    pytest.fail("startup check never finished")


def test_daemon_checks_once_before_opening_settings_and_never_installs(tmp_path, channel, role_config_path, monkeypatch):
    active = unpack(tmp_path, channel[0])
    config = load_config(role_config_path(tmp_path / "role"))
    monkeypatch.setattr(control, "installed", lambda: active)
    monkeypatch.setattr(portable, "_startup_binding", lambda: (config.path, "a" * 32))
    started, finish = Event(), Event()
    calls, actions = [], []
    target = channel[2][2]

    def discover(install):
        calls.append(install)
        started.set()
        assert finish.wait(8)
        return target

    monkeypatch.setattr(control, "check", discover)
    monkeypatch.setattr(control, "_schedule", lambda *args: actions.append(args))
    monkeypatch.setattr(control, "prepare", lambda *args: actions.append(args))
    with _daemon(config) as client:
        try:
            assert started.wait(4)  # No panel request has been made yet.
            assert client.get("/health").json() == {"status": "ok"}
            assert client.post("/panel/update/status").json()["checking"]
            assert client.post("/panel/update/check").status_code == 409
        finally:
            finish.set()
        state = _wait_for_discovery(client)
        assert state["candidate"] == {"version": target.version, "notes": target.notes, "key": target.key}
        assert client.post("/panel/update/status").json() == state
        assert calls == [active] and not actions
        assert not (active.deployment / "update.json").exists()
        assert not (active.current.parent / target.version).exists()
        assert client.post("/panel/update/check").json() == state["candidate"]
        assert calls == [active, active] and not actions


@pytest.mark.parametrize("mode", ["source", "foreground", "other-binding"])
def test_startup_skips_non_release_or_non_default_daemon(tmp_path, role_config_path, monkeypatch, mode):
    config = load_config(role_config_path(tmp_path / "role"))
    calls = []
    if mode != "source":
        monkeypatch.setattr(control, "installed", lambda: object())
    monkeypatch.setattr(portable, "_startup_binding", lambda: (tmp_path / "elsewhere", "a" * 32)
                        if mode == "other-binding" else (config.path, "a" * 32))
    monkeypatch.setattr(control, "check", lambda *args: calls.append(args))
    with _daemon(config, managed=mode != "foreground") as client:
        assert client.post("/panel/update/status").json() == {"enabled": False}
        # Unregistered paths fall through to the panel's GET-only StaticFiles mount.
        for action in ("check", "apply"):
            assert client.post("/panel/update/" + action, json={}).status_code == 405
    assert calls == []


def test_offline_startup_stays_quiet_and_manual_retry_refreshes_result(tmp_path, channel, role_config_path, monkeypatch):
    active = unpack(tmp_path, channel[0])
    config = load_config(role_config_path(tmp_path / "role"))
    monkeypatch.setattr(control, "installed", lambda: active)
    monkeypatch.setattr(portable, "_startup_binding", lambda: (config.path, "a" * 32))
    target = channel[2][2]
    attempts = iter([OSError("offline"), target, updates.FullPackageRequired(target), None])

    def discover(install):
        item = next(attempts)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(control, "check", discover)
    with _daemon(config) as client:
        assert _wait_for_discovery(client) == {"enabled": True, "current": active.release.version}
        assert client.get("/health").status_code == 200
        assert client.post("/panel/update/check").json()["key"] == target.key
        assert client.post("/panel/update/status").json()["candidate"]["key"] == target.key
        full = client.post("/panel/update/check").json()
        assert full["version"] == target.version and "完整安装包" in full["fullPackage"] and "key" not in full
        assert client.post("/panel/update/check").json() == {}
        state = client.post("/panel/update/status").json()
        assert state["checked"] and "candidate" not in state
