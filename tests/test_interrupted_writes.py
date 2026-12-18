"""One locked note or a simultaneous editor must not cost the rest of a role."""
from contextlib import closing
import errno
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from echomemo import cli, history, recovery
from echomemo.config import load_config
from echomemo.errors import WriteError
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService
from echomemo.writer import Writer


@pytest.fixture
def writer(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path / "sample"))
    return Writer(config, modules=load_modules(config))


def create(w, title="A", **options):
    return w.write("create", folder="Notes", title=title, content="Original text.",
                   summary="Before", keywords=["notes"], **options)


def append(w, node):
    return w.write("append", node_id=node.id, content="Extra text.", expected_hash=node.content_hash)


def batch(w, a, b):
    return w.batch_patch_frontmatter(
        {n.id: {"summary": "After"} for n in (a, b)},
        expected_hashes={n.id: n.content_hash for n in (a, b)})


def inspect(w, capsys, *args):
    assert cli.main(["recover", "--config", str(w.config.path), *args]) == 0
    return json.loads(capsys.readouterr().out)


def test_bad_path_and_staging_failure_never_prepare(writer, monkeypatch):
    a = create(writer)
    original = (writer.root / a.rel_path).read_bytes()
    with pytest.raises(WriteError) as long:
        writer.write("create", folder="New", sub_folder="x"*256, title="Too long", content="Text.",
                     summary="Test", keywords=["notes"])
    assert long.value.code == "invalid_path"
    assert not (writer.root / "New").exists()

    def disk_full(_):
        raise OSError(errno.ENOSPC, "No space left")

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", disk_full)
        with pytest.raises(WriteError) as full:
            append(writer, a)
        assert full.value.code == "write_failed"
    assert (writer.root / a.rel_path).read_bytes() == original
    assert not list(writer.root.rglob(".echomemo-*"))
    assert len(history.listing(writer)) == 1
    assert append(writer, a).ok


@pytest.mark.skipif(os.name != "nt", reason="Windows open files can deny rename")
def test_windows_busy_file_is_a_conflict_not_a_delayed_write(writer):
    a, b = create(writer), create(writer, "B")
    path = writer.root / a.rel_path
    original = path.read_bytes()
    with path.open("rb"):
        with pytest.raises(WriteError) as error:
            append(writer, a)
        assert error.value.code == "conflict"
        assert history.listing(writer)[0]["state"] == "conflict"
        with EchoMemoService(writer.config, writer.modules) as service:
            assert service.memory_read(b.id)["title"] == "B"
            assert append(service.writer, b).ok
            service.writer.rebuild()
    assert path.read_bytes() == original
    assert append(writer, a).ok


def test_blocked_second_file_preserves_first_and_history(writer, monkeypatch):
    a, b = create(writer), create(writer, "B")
    rename = Path.rename

    def busy(path, target):
        if path == writer.root / b.rel_path:
            raise PermissionError("busy")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", busy)
    with pytest.raises(WriteError) as error:
        batch(writer, a, b)
    result = writer.transaction_status(error.value.tx_id)
    assert result["state"] == "conflict" and result["applied"] == [a.rel_path]
    assert result["conflicts"] == {b.rel_path: b.content_hash}
    assert [f["applied"] for f in history.detail(writer, result["tx_id"])[0]["files"]] == [True, False]
    with writer.read_snapshot() as db:
        assert dict(db.execute("SELECT title,summary FROM nodes")) == {"A": "After", "B": "Before"}


@pytest.mark.parametrize("second_save", [False, True])
def test_editor_saves_at_rename_and_again_in_gap(writer, monkeypatch, second_save):
    a = create(writer)
    path = writer.root / a.rel_path
    original = path.read_bytes()
    first, second = original + b"\nEditor one", original + b"\nEditor two"
    rename = Path.rename

    def race(source, target):
        if source == path:
            editor = path.with_suffix(".editor")
            editor.write_bytes(first)
            editor.replace(path)
            moved = rename(source, target)
            if second_save:
                path.write_bytes(second)
            return moved
        return rename(source, target)

    monkeypatch.setattr(Path, "rename", race)
    with pytest.raises(WriteError) as error:
        append(writer, a)
    assert error.value.code == "conflict"
    tx = writer.transaction_status(error.value.tx_id)
    assert tx["state"] == "conflict" and not tx["applied"]
    assert path.read_bytes() == (second if second_save else first)
    if second_save:
        backup = tx["backups"][a.rel_path]
        assert (writer.root / backup).read_bytes() == first
        assert backup in str(error.value)
    else:
        assert not list(path.parent.glob(".echomemo-*"))
    with writer.read_snapshot() as db:
        assert db.execute("SELECT content_hash FROM nodes").fetchone()[0] == recovery.content_hash(path.read_bytes())


def test_exclusive_publish_does_not_replace_a_new_save(writer, monkeypatch):
    a = create(writer)
    path = writer.root / a.rel_path
    original = path.read_bytes()
    install = recovery._install

    def publish(source, target):
        target.write_bytes(original + b"\nNewer version")
        install(source, target)

    monkeypatch.setattr(recovery, "_install", publish)
    with pytest.raises(WriteError) as error:
        append(writer, a)
    assert error.value.code == "conflict"
    assert path.read_bytes() == original + b"\nNewer version"
    assert (writer.root / error.value.details["backups"][a.rel_path]).read_bytes() == original


def test_late_change_with_unchanged_size_and_time_keeps_editor_bytes(writer, monkeypatch):
    a = create(writer)
    path = writer.root / a.rel_path
    edited = path.read_bytes().replace(b"Original", b"External")
    install = recovery._install

    def concurrent_save(source, target):
        saved = source.with_suffix(".bak")
        stamp = saved.stat()
        saved.write_bytes(edited)
        os.utime(saved, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        install(source, target)

    monkeypatch.setattr(recovery, "_install", concurrent_save)
    with pytest.raises(WriteError) as error:
        append(writer, a)
    assert error.value.code == "conflict"
    assert (writer.root / error.value.details["backups"][a.rel_path]).read_bytes() == edited
    assert path.read_bytes().count(b"Extra text.") == 1


def test_batch_published_to_disk_but_not_readable_cannot_report_success(writer, monkeypatch):
    a, b = create(writer), create(writer, "B")
    read = writer.indexer._read_file

    def busy(relative, previous, force_hash):
        if relative == b.rel_path:
            raise PermissionError("File busy")
        return read(relative, previous, force_hash)

    with monkeypatch.context() as m:
        m.setattr(writer.indexer, "_read_file", busy)
        with pytest.raises(WriteError) as error:
            batch(writer, a, b)
        assert error.value.code == "conflict"
        status = writer.transaction_status(error.value.tx_id)
        assert status["applied"] == [a.rel_path, b.rel_path] and status["conflicts"] == {b.rel_path: None}
    writer.reconcile()
    with writer.read_snapshot() as db:
        assert dict(db.execute("SELECT title,summary FROM nodes")) == {"A": "After", "B": "After"}


def test_busy_displaced_version_is_locatable_without_blocking_other_notes(writer, monkeypatch):
    a, b = create(writer), create(writer, "B")
    path = writer.root / a.rel_path
    original = path.read_bytes()
    read = Path.read_bytes
    install = recovery._install
    rename = Path.rename
    locked = set()

    def lock_first(source, target):
        moved = rename(source, target)
        if source == path:
            locked.add(moved)
        return moved

    def deny_read(p):
        if p in locked:
            raise PermissionError("in use")
        return read(p)

    def deny_restore(source, target):
        if source in locked:
            raise PermissionError("in use")
        install(source, target)

    with monkeypatch.context() as m:
        m.setattr(Path, "rename", lock_first)
        m.setattr(Path, "read_bytes", deny_read)
        m.setattr(recovery, "_install", deny_restore)
        with pytest.raises(WriteError) as error:
            append(writer, a)
        assert error.value.code == "conflict"
        status = writer.transaction_status(error.value.tx_id)
        saved = status["backups"][a.rel_path]
        assert saved in str(error.value)
        assert append(writer, b).ok
    assert (writer.root / saved).read_bytes() == original


def test_recover_inspects_without_replaying_and_can_stop_an_incomplete_batch(writer, capsys):
    a, b = create(writer), create(writer, "B")

    def interrupt(phase, *_):
        if phase == "file_replaced":
            raise KeyboardInterrupt

    writer.store.checkpoint = interrupt
    with pytest.raises(KeyboardInterrupt):
        batch(writer, a, b)
    writer.store.checkpoint = None
    tx, = inspect(writer, capsys)["transactions"]
    assert tx["applied"] == [a.rel_path] and tx["pending"] == [b.rel_path]
    assert cli.main(["recover", "--config", str(writer.config.path), "--abort", a.tx_id]) == 1
    capsys.readouterr()
    assert inspect(writer, capsys)["transactions"] == [tx]
    stopped = inspect(writer, capsys, "--abort", tx["tx_id"])
    assert stopped["state"] == "conflict" and stopped["applied"] == [a.rel_path]
    assert not inspect(writer, capsys)["transactions"]
    with EchoMemoService(writer.config, writer.modules) as service:
        assert [service.memory_read(n.id)["summary"] for n in (a, b)] == ["After", "Before"]
        assert append(service.writer, b).ok


def test_abort_pending_create_reserves_request_and_preserves_proposed_content(writer, capsys):
    def interrupt(phase, *_):
        if phase == "prepared":
            raise KeyboardInterrupt

    writer.store.checkpoint = interrupt
    with pytest.raises(KeyboardInterrupt):
        create(writer, request_id="interrupted")
    writer.store.checkpoint = None
    tx, = inspect(writer, capsys)["transactions"]
    assert tx["pending"] == ["Notes/A.md"]
    assert not (writer.root / "Notes/A.md").exists()
    stopped = inspect(writer, capsys, "--abort", tx["tx_id"])
    assert stopped["state"] == "conflict" and not stopped["applied"]
    with pytest.raises(WriteError) as replay:
        create(writer, request_id="interrupted")
    assert replay.value.tx_id == tx["tx_id"]
    assert not (writer.root / "Notes/A.md").exists()
    change, = history.detail(writer, tx["tx_id"])
    assert "Original text." in change["files"][0]["new"]
    assert create(writer, request_id="fresh").ok


def test_pending_legacy_creation_with_impossible_component_is_settled(writer):
    path = "New/" + "x" * 256 + "/Note.md"
    change = recovery.FileMutation(path, None, b"---\nid: old\n---\nOld request.")
    tx = "2d3d516b8756431ba71dbfe46232fc2d"
    manifest = dict(files=[change.encode()], response={"ok": True, "tx_id": tx},
                    request_id="legacy", request_hash="legacy", hint_query=None)
    writer.store._record(tx, manifest, [change], {}, {})
    (writer.root / "New").mkdir()
    restarted = Writer(writer.config, modules=writer.modules)
    assert restarted.transaction_status(tx)["conflicts"] == {path: None}
    assert restarted.store.failed_request("legacy")["tx_id"] == tx
    assert create(restarted).ok


def test_only_the_old_staging_alias_is_removed_on_recovery(writer):
    def interrupted(phase, *_):
        if phase == "file_replaced":
            alias = writer.root / "Notes/.echomemo-hrg6w3zb.tmp"
            alias.hardlink_to(writer.root / "Notes/A.md")
            raise KeyboardInterrupt

    writer.store.checkpoint = interrupted
    with pytest.raises(KeyboardInterrupt):
        create(writer, request_id="retry")
    other = writer.root / "Notes/.echomemo-abcdefgh.tmp"
    other.write_bytes(b"unrelated")
    restarted = Writer(writer.config, modules=writer.modules)
    assert create(restarted, request_id="retry").ok
    assert (writer.root / "Notes/A.md").stat().st_nlink == 1
    assert other.read_bytes() == b"unrelated"


def test_db_error_after_file_publication_retries_without_appending_twice(writer, monkeypatch):
    a = create(writer)

    def fail(*_):
        raise OSError(errno.ENOSPC, "No space left")

    with monkeypatch.context() as m:
        m.setattr(writer.store, "publish", fail)
        with pytest.raises(WriteError) as pending:
            append(writer, a)
        assert pending.value.code == "recovery_pending"
        status = writer.store.status(pending.value.tx_id)
        assert status["state"] == "prepared" and status["applied"] == [a.rel_path]
    restarted = Writer(writer.config, modules=writer.modules)
    assert restarted.transaction_status(pending.value.tx_id)["state"] == "committed"
    assert (writer.root / a.rel_path).read_bytes().count(b"Extra text.") == 1


@pytest.mark.parametrize("step", ["moved", "linked", "created"])
def test_process_dies_inside_publication(writer, step):
    a = create(writer)
    script = """
import os,sys
from echomemo import recovery
from echomemo.config import load_config
from echomemo.writer import Writer
w = Writer(load_config(sys.argv[1]))
def interrupted(source, dest):
    if sys.argv[2] != 'moved':
        os.link(source, dest)
    os._exit(79)
recovery._install = interrupted
if sys.argv[2] == 'created':
    w.write('create', title='B', folder='Notes', content='Text.', summary='Test',
            keywords=['notes'], request_id='retry')
else:
    w.write('append', node_id=sys.argv[3], expected_hash=sys.argv[4], content='Extra text.')
"""
    cmd = [sys.executable, "-c", script, str(writer.config.path), step, a.id, a.content_hash]
    assert subprocess.run(cmd, timeout=30).returncode == 79
    with closing(writer.store.connect()) as db:
        tx, = db.execute("SELECT tx_id FROM mutation_log WHERE state='prepared'").fetchone()
    restarted = Writer(writer.config, modules=writer.modules)
    assert restarted.transaction_status(tx)["state"] == "committed"
    if step == "created":
        assert restarted.store.receipt("retry")[1]["tx_id"] == tx
    else:
        assert (writer.root / a.rel_path).read_bytes().count(b"Extra text.") == 1
    assert not list(writer.root.rglob(".echomemo-*"))
    assert all(p.stat().st_nlink == 1 for p in writer.root.rglob("*.md"))
