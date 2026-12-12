"""Read back the intended Markdown after a write, even around external edits."""

import errno
from hashlib import sha256
import os
from pathlib import Path
import sqlite3

import pytest

from echomemo.config import load_config
from echomemo.errors import IndexErrorState, WriteError
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService


@pytest.fixture
def service(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path / "sample"))
    with EchoMemoService(config, load_modules(config)) as library:
        yield library


def note(title, **extra):
    return dict(title=title, summary="通知", folder="02_Notes", keywords=["notice"], content="South gate.", **extra)


def change_id(path, old, new):
    before = path.stat()
    raw = path.read_bytes().replace(old.encode(), new.encode())
    path.write_bytes(raw)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert (path.stat().st_mtime_ns, path.stat().st_size) == (before.st_mtime_ns, before.st_size)
    return raw


def test_explicit_id_checks_external_edit_even_with_same_size_and_time(service):
    w = service.writer
    first = w.write("create", node_id="old_id", **note("A"))
    path = w.root / first.rel_path
    external = change_id(path, first.id, "new_id")
    with pytest.raises(WriteError) as conflict:
        w.write("create", node_id="new_id", request_id="other", **note("B"))
    assert conflict.value.code == "conflict"
    assert path.read_bytes() == external and not path.with_name("B.md").exists()
    assert service.memory_read("new_id")["rel_path"] == first.rel_path
    assert w.store.receipt("other") is None


@pytest.mark.parametrize("other_title", ["A", "Z"])
def test_late_duplicate_warns_on_read_and_blocks_receipt_until_resolved(service, other_title):
    w = service.writer
    other = w.write("create", node_id="other_note", **note(other_title))
    path = w.root / other.rel_path
    request = note("B", request_id="create-b")
    created = w.write("create", **request)
    saved = (w.root / created.rel_path).read_bytes()
    external = change_id(path, other.id, created.id)
    w.reconcile()
    read = service.memory_read(created.id)
    assert "duplicate_id" in read["warnings"]
    assert {read["rel_path"], *(item["detail"] for item in read["warning_details"]
                                if item["code"] == "duplicate_id")} == {other.rel_path, created.rel_path}
    with pytest.raises(WriteError) as replay:
        w.write("create", **request)
    assert replay.value.code == "conflict" and replay.value.tx_id == created.tx_id
    assert path.read_bytes() == external and (w.root / created.rel_path).read_bytes() == saved
    path.unlink()
    w.reconcile([path])
    fixed = service.memory_read(created.id)
    assert "duplicate_id" not in fixed["warnings"] and fixed["content_hash"] == created.content_hash
    assert w.write("create", **request) == created


def test_normal_automatic_create_reads_only_its_file_and_returns_original_receipt(service, monkeypatch):
    w = service.writer
    w.write("create", **note("Other"))
    read = w.indexer._read_file
    opened = []

    def track(relative, previous, force_hash):
        opened.append(relative)
        return read(relative, previous, force_hash)

    monkeypatch.setattr(w.indexer, "_read_file", track)
    request = note("New", request_id="new")
    created = w.write("create", **request)
    assert opened == [created.rel_path]
    assert service.memory_read(created.id)["content_hash"] == sha256((w.root / created.rel_path).read_bytes()).hexdigest()
    w.write("append", node_id=created.id, expected_hash=created.content_hash, content="Bring a pass.")
    assert w.write("create", **request) == created
    path = w.root / created.rel_path
    moved = path.rename(path.with_name("Moved.md"))
    with pytest.raises(WriteError) as replay:
        w.write("create", **request)
    assert replay.value.code == "conflict" and replay.value.tx_id == created.tx_id
    assert moved.exists() and not path.exists()


@pytest.mark.parametrize("title", ["A", "Z"])
def test_duplicate_discovered_during_publication_never_gets_a_receipt(service, monkeypatch, title):
    w = service.writer
    original = w.write("create", **note("B"))
    untouched = w.write("create", **note("Unrelated"))
    # Simulate an automatic proposal overtaken by an external save, on either
    # side of the indexer's path ordering.
    monkeypatch.setattr(w, "_automatic_id", lambda _: original.id)
    with pytest.raises(WriteError) as conflict:
        w.write("create", **note(title, request_id="collision"))
    assert conflict.value.code == "conflict" and w.store.receipt("collision") is None
    assert w.transaction_status(conflict.value.tx_id)["state"] == "conflict"
    assert "duplicate_id" in service.memory_read(original.id)["warnings"]
    assert sha256((w.root / original.rel_path).read_bytes()).hexdigest() == original.content_hash
    assert (w.root / f"02_Notes/{title}.md").is_file()
    read = w.indexer._read_file

    def track(relative, previous, force_hash):
        assert relative != untouched.rel_path
        return read(relative, previous, force_hash)

    monkeypatch.setattr(w.indexer, "_read_file", track)
    w.reconcile([original.rel_path])


def test_changed_before_index_publication_never_saves_success_receipt(service):
    w = service.writer
    request = note("Notice", request_id="notice")

    def edit(phase, tx_id, relative):
        if phase == "file_replaced":
            path = w.root / relative
            path.write_bytes(path.read_bytes().replace(b"South gate", b"North gate"))

    w.store.checkpoint = edit
    with pytest.raises(WriteError) as conflict:
        w.write("create", **request)
    assert conflict.value.code == "conflict"
    assert w.store.receipt("notice") is None
    status = w.transaction_status(conflict.value.tx_id)
    assert status["state"] == "conflict" and status["applied"] == ["02_Notes/Notice.md"]
    assert b"North gate" in (w.root / status["applied"][0]).read_bytes()
    with pytest.raises(WriteError) as replay:
        w.write("create", **request)
    assert replay.value.tx_id == conflict.value.tx_id


def test_hardlink_only_removes_one_note_and_restores_its_links(service, tmp_path):
    w = service.writer
    blocked = w.write("create", **note("Compass", pinned="core"))
    healthy = w.write("create", **note("Directions", updates=[blocked.id]))
    path = w.root / blocked.rel_path
    raw = path.read_bytes()
    alias = tmp_path / "link.md"
    assert "Compass" in service.memory_boot()
    alias.hardlink_to(path)
    with EchoMemoService(service.config, service.modules) as reopened:
        assert reopened.memory_read(healthy.id)["updates"][0]["exists"] is False
        with pytest.raises(WriteError) as missing:
            reopened.memory_read(blocked.id)
        assert missing.value.code == "not_found"
        assert not reopened.indexer.search("Compass")
        assert "Compass" not in reopened.memory_boot()
        issues = reopened.manager.inspect_library()["audit"]["index_issues"]
        assert [(i["rel_path"], i["code"]) for i in issues] == [(blocked.rel_path, "linked_path")]
        before = reopened.indexer.revisions()
        assert reopened.writer.reconcile().index_revision == before[0]
        assert reopened.writer.rebuild().issues == 1
        assert reopened.writer.write("append", node_id=healthy.id, expected_hash=healthy.content_hash,
                                     content="Bring a map.").ok
    assert alias.read_bytes() == path.read_bytes() == raw
    alias.unlink()
    assert w.reconcile(force_hash=False).issues == 0
    assert service.memory_read(healthy.id)["updates"][0]["exists"] is True
    assert service.memory_read(blocked.id)["content_hash"] == blocked.content_hash
    assert "Compass" in service.memory_boot()


@pytest.mark.skipif(os.name != "nt", reason="Windows exclusive file handle")
def test_windows_locked_file_is_retried_after_release(service):
    import win32file

    w = service.writer
    busy = w.write("create", **note("Locked"))
    healthy = w.write("create", **note("Available"))
    path = w.root / busy.rel_path
    path.write_bytes(path.read_bytes() + b"\nUpdated in another editor.")
    locked = win32file.CreateFile(str(path), win32file.GENERIC_READ, 0, None, win32file.OPEN_EXISTING, 0, None)
    try:
        with EchoMemoService(service.config, service.modules) as reopened:
            assert reopened.memory_read(healthy.id)["title"] == "Available"
            assert reopened.writer.reconcile([path]).issues == 1
            assert reopened.writer.reconcile().issues == 1
            assert not reopened.indexer.search("Locked")
            assert reopened.writer.write("create", **note("Another")).ok
    finally:
        locked.Close()
    assert w.reconcile([path]).issues == 0
    assert "another editor" in service.memory_read(busy.id)["body"]


def test_unreadable_file_removes_old_search_result_and_can_recover(service, monkeypatch):
    w = service.writer
    blocked = w.write("create", **note("Compass"))
    path = w.root / blocked.rel_path
    original = Path.open

    def deny(file, *args, **kwargs):
        if file == path:
            raise PermissionError("File busy")
        return original(file, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", deny)
        assert w.reconcile([path]).issues == 1
        assert w.write("create", **note("Map")).ok
        assert w.rebuild().issues == 1
        assert not w.indexer.search("Compass")
        with w.read_snapshot() as db:
            assert db.execute("SELECT rel_path,code FROM index_issues").fetchall() == [
                (blocked.rel_path, "unreadable_path")]
    assert w.reconcile(force_hash=False).issues == 0
    assert w.indexer.search("Compass")[0].node_id == blocked.id


def test_global_errors_still_abort_and_leave_index_intact(service, monkeypatch):
    w = service.writer
    item = w.write("create", **note("Original"))
    with monkeypatch.context() as patch:
        def fail(*args):
            raise sqlite3.OperationalError("database is full")
        patch.setattr(w.indexer, "_insert_node", fail)
        with pytest.raises(sqlite3.OperationalError):
            w.rebuild()
    with monkeypatch.context() as patch:
        def exhausted(*args):
            raise OSError(errno.EMFILE, "Too many open files")
        patch.setattr(w.indexer, "_read_file", exhausted)
        with pytest.raises(OSError, match="Too many open files"):
            w.reconcile()
    w.root.rename(w.root.with_name("unavailable"))
    with pytest.raises(IndexErrorState):
        w.reconcile()
    with pytest.raises(IndexErrorState):
        w.reconcile([item.rel_path])
    assert service.memory_read(item.id)["content_hash"] == item.content_hash
