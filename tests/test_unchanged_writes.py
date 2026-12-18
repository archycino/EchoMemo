"""Reapplying a valid edit must keep the version the caller actually reviewed."""

from datetime import date
from hashlib import sha256

import pytest

from echomemo import history
from echomemo.config import load_config
from echomemo.manage import MemoryManager
from echomemo.writer import WriteError, Writer


@pytest.fixture
def writer(tmp_path, role_config_path):
    return Writer(load_config(role_config_path(tmp_path / "profile")), today=lambda: date(2026, 12, 4))


def create(writer, key, **fields):
    return writer.write("create", node_id=key, title=key, summary=key, keywords=[key],
                        content="第一行\n第二行\n", **fields)


def reviewed(writer, *notes):
    manager = MemoryManager(writer)
    manager.dream_finish(processed={note.id: note.content_hash for note in notes},
                         guide_version=manager.dream_digest()["skill"]["version"])
    writer.today = lambda: date(2026, 12, 5)
    return manager


def test_repeated_edits_across_days_keep_the_reviewed_version(writer):
    source = create(writer, "source")
    note = create(writer, "note", derives=[source.id])
    manager = reviewed(writer, source, note)
    path = writer.root / note.rel_path
    before = path.read_bytes(), path.stat().st_mtime_ns, writer.indexer.revisions()
    for mode, fields in [
        ("update", dict(add_relations={"derives": [source.id, source.id]})),
        ("update", dict(remove_relations={"extends": [source.id]})),
        ("update", dict(summary="note", date="2026-12-04", keywords=["note"], derives=[source.id])),
        ("update", dict(pinned=False, status="active", topics=[], importance=3)),
        ("update", dict(content="第一行\r\n第二行\r\n")),
        ("patch", dict(old_text="第一行\n", new_text="第一行\r\n")),
    ]:
        result = writer.write(mode, node_id=note.id, expected_hash=note.content_hash, **fields)
        assert result.ok and result.unchanged and result.tx_id is None
        assert result.content_hash == note.content_hash and result.auto_filled == {}
    assert (path.read_bytes(), path.stat().st_mtime_ns, writer.indexer.revisions()) == before
    assert len(history.listing(writer)) == 2
    assert manager.dream_digest()["pending"] == []

    changed = writer.write("append", node_id=note.id, expected_hash=note.content_hash,
                           add_relations={"derives": [source.id]}, content="第三行")
    assert not changed.unchanged and changed.tx_id and changed.auto_filled == {"updated": "2026-12-05"}
    assert changed.content_hash != note.content_hash
    assert [row["id"] for row in manager.dream_digest()["pending"]] == [note.id]


def test_retag_returns_every_receipt_but_only_writes_changed_members(writer):
    topic = create(writer, "topic", layer="L_topic")
    stay = create(writer, "stay", topics=[topic.id])
    join = create(writer, "join")
    manager = reviewed(writer, topic, stay, join)
    path = writer.root / stay.rel_path
    before = path.read_bytes(), path.stat().st_mtime_ns
    hashes = {n.id: n.content_hash for n in (stay, join)}
    request = dict(node_ids=[stay.id, join.id], add_topics=[topic.id], remove_topics=["absent"])
    with pytest.raises(WriteError) as stale:
        manager.topic_retag(**request, expected_hashes={**hashes, stay.id: "stale"})
    assert stale.value.code == "conflict" and len(history.listing(writer)) == 3

    mixed = manager.topic_retag(**request, expected_hashes=hashes)
    stayed, joined = mixed["nodes"][stay.id], mixed["nodes"][join.id]
    assert stayed["unchanged"] and stayed["content_hash"] == stay.content_hash and stayed["auto_filled"] == {}
    assert not joined["unchanged"] and joined["auto_filled"] == {"updated": "2026-12-05"}
    assert writer.transaction_status(mixed["tx_id"])["paths"] == [join.rel_path]
    assert history.summary(writer)[0]["files"] == [join.rel_path]
    assert [row["id"] for row in manager.dream_digest()["pending"]] == [join.id]
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before

    writer.today = lambda: date(2026, 12, 6)
    hashes[join.id] = joined["content_hash"]
    repeated = manager.topic_retag(**request, expected_hashes=hashes)
    assert repeated["ok"] and repeated["unchanged"] and repeated["tx_id"] is None
    assert set(repeated["nodes"]) == set(hashes)
    for key, node in repeated["nodes"].items():
        assert node["unchanged"] and node["auto_filled"] == {} and node["content_hash"] == hashes[key]
    assert len(history.listing(writer)) == 4


def test_legacy_noops_leave_frontmatter_and_newlines_intact_and_still_validate(writer):
    path = writer.root / "02_Notes" / "legacy.md"
    path.parent.mkdir(exist_ok=True)
    raw = (b"\xef\xbb\xbf---\r\nid: legacy\r\nkeywords: [a, b] # keep\r\ndate: 2026-12-01\r\n"
           b"pinned: 'false'\r\n---\r\nTwice.\r\nTwice.\n")
    path.write_bytes(raw)
    digest = sha256(raw).hexdigest()
    same = writer.patch_metadata("legacy", {"keywords": ["a", "b"], "date": "2026-12-01"}, expected_hash=digest)
    assert same.unchanged and same.content_hash == digest and "missing_summary" in same.warnings
    batch = writer.batch_patch_frontmatter({"legacy": {"topics": []}}, expected_hashes={"legacy": digest})
    assert batch["unchanged"] and batch["tx_id"] is None
    for mode, fields, code in [
        ("update", dict(keywords=["a", "b"], expected_hash="stale"), "conflict"),
        ("update", dict(content="Twice.\nTwice.\n"), "missing_fields"),
        ("update", dict(summary=""), "missing_fields"),
        ("update", dict(remove_relations={"extends": []}), "invalid_arguments"),
        ("patch", dict(old_text="Twice.", new_text="Twice."), "invalid_markdown"),
        ("patch", dict(old_text="Missing", new_text="Missing"), "invalid_markdown"),
    ]:
        with pytest.raises(WriteError) as error:
            writer.write(mode, node_id="legacy", **({"expected_hash": digest} | fields))
        assert error.value.code == code
    assert path.read_bytes() == raw and not history.listing(writer)


def test_explicit_repairs_count_even_when_the_read_view_is_the_same(writer):
    path = writer.root / "02_Notes" / "legacy.md"
    path.parent.mkdir(exist_ok=True)
    raw = b"---\nid: legacy\nstatus: typo\nnote_refs: [guide.md]\n---\nObsidian: [[guide.md]]\n"
    path.write_bytes(raw)
    fixed = writer.patch_metadata("legacy", {"status": "active"}, expected_hash=sha256(raw).hexdigest())
    assert not fixed.unchanged and b"status: active" in path.read_bytes()
    cleared = writer.patch_metadata("legacy", {"note_refs": []}, expected_hash=fixed.content_hash)
    assert not cleared.unchanged and b"note_refs: []" in path.read_bytes()
    with writer.locked_documents({"legacy"}) as docs:
        assert docs["legacy"].note_refs == ("guide.md",)
    assert writer.patch_metadata("legacy", {"note_refs": []}, expected_hash=cleared.content_hash).unchanged


def test_pin_warnings_follow_archive_or_pin_changes_only(writer):
    archived = create(writer, "archived", status="archived")
    pinned = writer.patch_metadata(archived.id, {"pinned": "pinned"}, expected_hash=archived.content_hash)
    assert "archived_still_pinned" in pinned.warnings
    core = writer.batch_patch_frontmatter({archived.id: {"pinned": "core"}},
                                          expected_hashes={archived.id: pinned.content_hash})["nodes"][archived.id]
    assert "archived_still_pinned" in core["warnings"]
    same = writer.patch_metadata(archived.id, {"status": "archived"}, expected_hash=core["content_hash"])
    assert same.unchanged and "archived_still_pinned" not in same.warnings
    edited = writer.patch_metadata(archived.id, {"summary": "补录"}, expected_hash=core["content_hash"])
    assert "archived_still_pinned" not in edited.warnings


def test_topic_metadata_hints_do_not_change_imported_types_or_leave_empty_fields_on_details(writer):
    topic = create(writer, "topic", layer="L_topic", module_type="unlisted")
    assert "unknown_module_type" in topic.warnings
    edited = writer.patch_metadata(topic.id, {"summary": "新摘要"}, expected_hash=topic.content_hash)
    assert "unknown_module_type" not in edited.warnings
    assert b"module_type: unlisted" in (writer.root / topic.rel_path).read_bytes()
    note = create(writer, "note", module_type="", group=" ", request_id="once")
    assert create(writer, "note", module_type="", group=" ", request_id="once") == note
    with pytest.raises(WriteError, match="request ID"):
        create(writer, "note", request_id="once")
    assert writer.patch_metadata(note.id, {"module_type": "", "group": ""}, expected_hash=note.content_hash).unchanged
    writer.batch_patch_frontmatter({note.id: {"group": "", "module_type": "", "summary": "新摘要"}},
                                   expected_hashes={note.id: note.content_hash})
    raw = (writer.root / note.rel_path).read_bytes()
    assert b"group:" not in raw and b"module_type:" not in raw
