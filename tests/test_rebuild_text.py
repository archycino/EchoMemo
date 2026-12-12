"""The original files alone must reproduce the same directed memory graph."""
import json
from pathlib import Path
import sqlite3

import pytest

from echomemo.cli import main
from echomemo.config import load_config
from echomemo.errors import IndexErrorState
from echomemo.modules import load_modules
from echomemo.rebuild_text import rebuild_text
from echomemo.recovery import existing_library_id
from echomemo.service import EchoMemoService


def graph(service):
    with service.indexer.snapshot() as db:
        return tuple(sorted(db.execute(sql)) for sql in (
            "SELECT node_id,layer,content_hash FROM nodes",
            "SELECT child_id,topic_id,sort_order FROM node_topics",
            "SELECT src_id,rel_type,dst_id FROM node_relations",
        ))


@pytest.mark.parametrize("state", ["current", "missing", "damaged", "foreign_format", "portable"])
def test_only_markdown_needed_for_topics_edges_and_readback(tmp_path, role_config_path, capsys, state):
    config = load_config(role_config_path(tmp_path / "dev/sample"))
    root = config.memory.memory_dir
    modules = load_modules(config)
    with EchoMemoService(config, modules) as service:
        def add(key, text, **meta):
            return service.memory_write("create", node_id=key, title=key, summary=key, keywords=[key],
                                        content=text, **meta)
        add("T1", "First", layer="L_topic")
        add("T2", "Next", layer="L_topic", succeeds_topic=["T1"])
        add("A17", "Thursday, paper receipt", topics=["T1"])
        add("B18", "# Place\n## Change\nEchoMemo south gate. See [[A17]].", topics=["T2", "T1"],
            updates=["A17"], extends=["A17"], caused_by=["A17"], derives=["A17"])
        before = graph(service)
        assert len(before[0]) == 4 and len(before[1]) == 3
        assert {kind for _, kind, _ in before[2]} == {
            "updates", "extends", "caused_by", "derives", "succeeds_topic", "wikilink"}
    marker = config.path.parent / ".echomemo-initialized"
    identity = marker.read_bytes()
    original = {p: p.read_bytes() for p in root.rglob("*.md")}
    if state == "portable":
        # Carry only Markdown to a different role. Even the original paths disappear.
        bundle = tmp_path / "旅行箱"
        for path, raw in original.items():
            dest = bundle / path.relative_to(root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
        config.path.parent.rename(tmp_path / "unavailable")
        assert main(["init", "--home", str(tmp_path / "arrival"), "--env", "profiles",
                     "--profile", "reader", "--from-markdown", str(bundle)]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["copied"] == result["indexed"] == 4
        fresh = load_config(Path(result["config"]))
        bundle.rename(tmp_path / "disconnected")
        with EchoMemoService(fresh, load_modules(fresh)) as service:
            assert graph(service) == before
            assert service.memory_read("B18")["updates"][0]["id"] == "A17"
            assert "paper receipt" in service.memory_read("A17")["body"]
        for path, raw in original.items():
            assert (fresh.memory.memory_dir / path.relative_to(root)).read_bytes() == raw
        return
    database = config.data_dir / "index.sqlite"
    if state == "missing":
        database.unlink()
    elif state == "damaged":
        database.write_bytes(b"not a database")
        marker.write_bytes(b"unreadable")
    elif state == "foreign_format":
        with sqlite3.connect(database) as db:
            db.execute("UPDATE meta_state SET value='unknown' WHERE key='index_format'")
        db.close()
    old_marker = marker.read_bytes()
    old_db = database.read_bytes() if database.exists() else None
    (config.data_dir / "keep").write_bytes(b"local state")
    assert main(["rebuild", "--config", str(config.path), "--from-markdown"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["indexed"], result["topics"], result["mounts"], result["relations"]) == (4, 2, 3, 6)
    backup = Path(result["backup"])
    assert (backup / marker.name).read_bytes() == old_marker
    assert (backup / ".data/keep").read_bytes() == b"local state"
    if old_db is not None:
        assert (backup / ".data/index.sqlite").read_bytes() == old_db
    assert existing_library_id(root, config.role_key) == result["library_id"]
    assert marker.read_bytes() != identity
    with EchoMemoService(config, modules) as service:
        assert graph(service) == before
        hit = service.memory_recall(queries=["echomemo"], scope="self")["hits"][0]
        doc = service.memory_read(hit["id"], section_idx=hit["section_idx"])
        assert "south gate" in doc["body"] and doc["updates"][0]["id"] == "A17"
        assert "paper receipt" in service.memory_read("A17")["body"]
    assert original == {p: p.read_bytes() for p in root.rglob("*.md")}


def test_failed_identity_publication_restores_previous_state(tmp_path, role_config_path, monkeypatch):
    config = load_config(role_config_path(tmp_path / "dev/sample"))
    modules = load_modules(config)
    with EchoMemoService(config, modules):
        pass
    identity = existing_library_id(config.memory.memory_dir, config.role_key)
    original = Path.replace
    def fail_marker(self, target):
        if self.name == ".echomemo-initialized":
            raise PermissionError("busy marker")
        return original(self, target)
    monkeypatch.setattr(Path, "replace", fail_marker)
    with pytest.raises(PermissionError, match="busy marker"):
        rebuild_text(config, modules)
    assert existing_library_id(config.memory.memory_dir, config.role_key) == identity
    with EchoMemoService(config, modules):
        pass


def test_partial_bundle_keeps_unresolved_edges_visible(tmp_path, capsys):
    source = tmp_path / "part"
    source.mkdir()
    raw = b"---\nid: B18\ntopics: [T2]\nupdates: [A17]\n---\nSouth gate."
    (source / "notice.md").write_bytes(raw)
    assert main(["init", "--home", str(tmp_path / "home"), "--env", "profiles",
                 "--profile", "reader", "--from-markdown", str(source)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["mounts"] == result["relations"] == 1
    assert {("virtual_topic", "T2"), ("missing_target", "updates → A17")} <= {
        (issue["code"], issue["detail"]) for issue in result["issues"]
    }
    assert (Path(result["config"]).parent / "Memory/02_Notes/notice.md").read_bytes() == raw


def test_only_invalid_or_loose_files_never_replace_existing_state(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path / "dev/sample"))
    modules = load_modules(config)
    memory = config.memory.memory_dir
    with EchoMemoService(config, modules):
        pass
    before = existing_library_id(memory, config.role_key)
    (memory / "loose.md").write_bytes(b"Keep this note")
    with pytest.raises(IndexErrorState, match="loose.md"):
        rebuild_text(config, modules)
    assert existing_library_id(memory, config.role_key) == before
    assert (memory / "loose.md").read_bytes() == b"Keep this note"
    (memory / "notes").mkdir(exist_ok=True)
    (memory / "notes/ok.md").write_bytes(b"An ordinary note.")
    report = rebuild_text(config, modules)
    assert report["indexed"] == 1
    assert any(i["code"] == "loose_markdown" for i in report["issues"])


def test_linked_marker_is_not_copied_or_replaced(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path / "dev/sample"))
    modules = load_modules(config)
    with EchoMemoService(config, modules):
        pass
    marker = config.path.parent / ".echomemo-initialized"
    original = marker.read_bytes()
    (tmp_path / "other").hardlink_to(marker)
    with pytest.raises(IndexErrorState, match="identity marker"):
        rebuild_text(config, modules)
    assert marker.read_bytes() == original
    assert not (config.path.parent.parent / ".echomemo-backups").exists()
