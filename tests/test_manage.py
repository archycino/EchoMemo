from contextlib import closing
from datetime import UTC, date, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from echomemo.config import load_config
from echomemo.copy_profile import copy_profile
from echomemo.manage import MemoryManager
from echomemo.markdown import parse_markdown, patch_frontmatter
from echomemo.modules import ModuleRegistry
from echomemo.recovery import INDEX_FORMAT
from echomemo.writer import WriteError, Writer


PROJECT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 4)


@pytest.fixture
def manager(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path / "repo", vault=True))
    modules = ModuleRegistry.load(PROJECT / "modules.toml")
    writer = Writer(config, modules=modules, today=lambda: TODAY)
    return MemoryManager(writer)


def test_title_as_virtual_topic_is_diagnosed_without_remounting(manager):
    real = topic(manager, "河灯")
    child = detail(manager, "席数", topics=["河灯", "有意挂载"])
    virtual = {row["id"]: row for row in manager.audit()["virtual_topics"]}
    assert virtual["河灯"]["matching_title_ids"] == [real.id]
    assert virtual["有意挂载"] == dict(id="有意挂载", child_ids=[child.id])
    assert document(manager, child).topics == ("河灯", "有意挂载")


def document(manager, result):
    raw = (manager.writer.root / result.rel_path).read_bytes()
    return parse_markdown(raw, result.rel_path)


def test_write_rejects_new_self_update_but_allows_repair(manager):
    w = manager.writer
    with pytest.raises(WriteError, match="updates"):
        detail(manager, "Old", node_id="old", updates=["old"], request_id="retry")
    old = detail(manager, "Old", node_id="old", date="2022-06-17", request_id="retry")
    path = w.root / old.rel_path
    original = path.read_bytes()
    with pytest.raises(WriteError, match="updates"):
        w.write("append", node_id=old.id, expected_hash=old.content_hash,
                date="2023-04-26", updates=[old.id], content="New agreement")
    assert path.read_bytes() == original
    assert manager.audit()["evolution_cycles"] == []
    added = w.write("append", node_id=old.id, expected_hash=old.content_hash, content="More context")
    assert document(manager, added).date == "2022-06-17"
    newer = detail(manager, "New", updates=[old.id])
    assert document(manager, newer).updates == (old.id,)
    path.write_bytes(patch_frontmatter(path.read_bytes(), {"updates": [old.id]}))
    w.reconcile()
    assert [old.id] in manager.audit()["evolution_cycles"]
    changed = w.patch_metadata(old.id, {"date": "2022-06-18"}, expected_hash=sha256(path.read_bytes()).hexdigest())
    assert document(manager, changed).date == "2022-06-18"
    fixed = w.patch_metadata(old.id, {"updates": []}, expected_hash=changed.content_hash)
    assert not document(manager, fixed).updates
    assert manager.audit()["evolution_cycles"] == []


def test_batch_rejects_self_update_before_any_file_changes(manager):
    a, b = detail(manager, "A"), detail(manager, "B")
    hashes = {n.id: n.content_hash for n in (a, b)}
    with pytest.raises(WriteError, match="updates"):
        manager.writer.batch_patch_frontmatter(
            {a.id: {"importance": 5}, b.id: {"updates": [b.id]}}, expected_hashes=hashes)
    assert {n.id: document(manager, n).content_hash for n in (a, b)} == hashes


def test_empty_review_and_ambiguous_retag_leave_progress_and_membership_alone(manager):
    drawer = topic(manager, "Drawer")
    child = detail(manager, "Note")
    before = manager.dream_digest()["progress"]
    for processed in (None, {}):
        with pytest.raises(WriteError, match="processed"):
            manager.dream_finish(processed=processed)
    for ids in ([], [drawer.id]):
        with pytest.raises(WriteError, match="disjoint"):
            manager.topic_retag(node_ids=[child.id], add_topics=ids, remove_topics=ids,
                                expected_hashes={child.id: child.content_hash})
    assert document(manager, child).content_hash == child.content_hash
    assert manager.dream_digest()["progress"] == before


def test_merge_checks_membership_even_when_editor_preserves_size_and_time(manager):
    source, target = topic(manager, "Source"), topic(manager, "Target")
    child = detail(manager, "Member", topics=[target.id])
    path = manager.writer.root / child.rel_path
    stat = path.stat()
    path.write_bytes(path.read_bytes().replace(target.id.encode(), source.id.encode()))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    hashes = {n.id: n.content_hash for n in (source, target)}
    with pytest.raises(WriteError) as missing:
        manager.topic_merge(source_topic=source.id, target_topic=target.id, expected_hashes=hashes)
    assert missing.value.details["missing_hashes"] == [child.id]
    assert document(manager, source).status == "active"
    hashes[child.id] = sha256(path.read_bytes()).hexdigest()
    result = manager.topic_merge(source_topic=source.id, target_topic=target.id, expected_hashes=hashes)
    assert set(result["nodes"]) == set(hashes)
    assert document(manager, child).topics == (target.id,)


def topic(manager, title, **metadata):
    metadata.setdefault("summary", title)
    metadata.setdefault("keywords", [title])
    return manager.writer.write("create", layer="L_topic", title=title, content=f"{title} 正文\n", **metadata)


def detail(manager, title, **metadata):
    metadata.setdefault("summary", title)
    metadata.setdefault("keywords", [title])
    return manager.writer.write("create", folder="02_Notes", title=title, content=f"{title} 正文\n", **metadata)


def change_on_disk(manager, result, **metadata):
    path = manager.writer.root / result.rel_path
    raw = patch_frontmatter(path.read_bytes(), metadata)
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def test_group_retag_and_merge_use_complete_current_disk_batch(manager):
    source = topic(manager, "源", module_type="persona", pinned="core")
    target = topic(manager, "目标", extends=["earlier"])
    extra = topic(manager, "其他")
    child = detail(manager, "常驻细则", pinned="core", topics=[extra.id, source.id, target.id])
    other = detail(manager, "独立细则", topics=[extra.id])
    original_bodies = {entry.id: document(manager, entry).body_bytes for entry in (source, target, child, other)}
    group = manager.topic_group(topic_ids=[source.id, target.id], group="同一分组",
                                expected_hashes={source.id: source.content_hash, target.id: target.content_hash})
    assert document(manager, source).group == document(manager, target).group == "同一分组"
    with pytest.raises(WriteError) as wrong_layer:
        manager.topic_group(topic_ids=[child.id], group="", expected_hashes={child.id: child.content_hash})
    assert wrong_layer.value.code == "invalid_layer"
    retag = manager.topic_retag(node_ids=[other.id], add_topics=[source.id, source.id], remove_topics=["stale"],
                               expected_hashes={other.id: other.content_hash})
    assert document(manager, other).topics == (extra.id, source.id)
    hashes = {
        source.id: group["nodes"][source.id]["content_hash"],
        target.id: group["nodes"][target.id]["content_hash"],
        child.id: child.content_hash,
        other.id: retag["nodes"][other.id]["content_hash"],
    }

    # No watcher reconciliation has run since this external file arrived.
    external = manager.writer.root / "02_Notes" / "晚到细则.md"
    external_raw = f"---\nid: late_child\ntopics: [{source.id}]\n---\n外部原文\n".encode()
    external.write_bytes(external_raw)
    with pytest.raises(WriteError) as missing:
        manager.topic_merge(source_topic=source.id, target_topic=target.id, expected_hashes=hashes)
    assert missing.value.code == "expected_hash_required" and missing.value.details["missing_hashes"] == ["late_child"]
    assert document(manager, source).status == "active" and external.read_bytes() == external_raw

    result = manager.topic_merge(source_topic=source.id, target_topic=target.id,
                                 expected_hashes=hashes | {"late_child": sha256(external_raw).hexdigest()})
    transaction = manager.audit(tx_id=result["tx_id"])["transaction"]
    assert transaction["state"] == "committed" and transaction["response"] == result
    assert result["nodes"][source.id]["pinned"] == "core"
    assert "archived_still_pinned" in result["nodes"][source.id]["warnings"]
    assert "archived_still_pinned" not in result["nodes"][child.id]["warnings"]
    source_now, target_now = document(manager, source), document(manager, target)
    assert source_now.status == "archived" and source_now.pinned == "core"
    assert target_now.extends == ("earlier",) and target_now.succeeds_topic == (source.id,) and target_now.group == "同一分组"
    assert not source_now.topics and not target_now.topics
    assert document(manager, child).topics == (extra.id, target.id)
    assert document(manager, child).pinned == "core"
    assert document(manager, other).topics == (extra.id, target.id)
    assert parse_markdown(external.read_bytes(), "02_Notes/晚到细则.md").topics == (target.id,)
    for entry in (source, target, child, other):
        assert document(manager, entry).body_bytes == original_bodies[entry.id]


def test_finish_tracks_exact_versions_without_changing_content_revision(manager):
    drawer = topic(manager, "Core", pinned="core", module_type="persona")
    child = detail(manager, "Child", topics=[drawer.id])
    digest = manager.dream_digest()
    assert {item["id"] for item in digest["pending"]} == {drawer.id, child.id}
    with pytest.raises(WriteError, match="guide_version"):
        manager.dream_finish(processed={child.id: child.content_hash})
    before = manager.writer.indexer.revisions()
    manager.dream_finish(processed={child.id: child.content_hash}, guide_version=digest["skill"]["version"])
    assert manager.writer.indexer.revisions() == before
    assert [item["id"] for item in manager.dream_digest()["pending"]] == [drawer.id]
    change_on_disk(manager, child, summary="changed")
    with pytest.raises(WriteError, match="Re-read"):
        manager.dream_finish(processed={child.id: child.content_hash}, guide_version=manager.dream_digest()["skill"]["version"])
    assert manager.dream_digest()["progress"]["pending"] == 2


@pytest.mark.parametrize(("phase", "external_conflict"), [
    ("file_replaced", False), ("file_replaced", True), ("published", False),
])
def test_merge_review_state_follows_commit_across_abrupt_restart(manager, phase, external_conflict):
    source = topic(manager, "中断源", pinned="core")
    target = topic(manager, "中断目标")
    moved = detail(manager, "A 已迁走子项", topics=[source.id])
    later = detail(manager, "Z 尚未迁走子项", topics=[source.id])
    manager.dream_finish(processed={moved.id: moved.content_hash}, guide_version=manager.dream_digest()["skill"]["version"])
    options = {"source_topic": source.id, "target_topic": target.id, "expected_hashes": {
        entry.id: entry.content_hash for entry in (source, target, moved, later)
    }}
    worker = """
from datetime import date
import json
import os
import sys

from echomemo.config import load_config
from echomemo.manage import MemoryManager
from echomemo.modules import ModuleRegistry
from echomemo.writer import Writer

config, modules, phase, child_path, options = sys.argv[1:]

def stop(current, tx_id, path):
    if current == phase and (path is None or path == child_path):
        os._exit(71)

manager = MemoryManager(Writer(load_config(config), modules=ModuleRegistry.load(modules),
                               today=lambda: date(2026, 12, 4), checkpoint=stop))
manager.topic_merge(**json.loads(options))
"""
    writer = manager.writer
    process = subprocess.run([sys.executable, "-c", worker, str(writer.config.path), str(PROJECT / "modules.toml"),
                              phase, moved.rel_path, json.dumps(options)], capture_output=True, timeout=35)
    assert process.returncode == 71, process.stderr.decode(errors="replace")
    assert document(manager, moved).topics == (target.id,)
    with closing(writer.store.connect()) as connection:
        tx_id, state = connection.execute("SELECT tx_id, state FROM mutation_log ORDER BY rowid DESC LIMIT 1").fetchone()
    if phase == "published":
        assert state == "committed"
        assert document(manager, later).topics == (target.id,)
    else:
        assert state == "prepared"
        assert document(manager, later).topics == (source.id,)
    if external_conflict:
        target_hash = change_on_disk(manager, target, summary="外部版本")

    recovered = MemoryManager(Writer(writer.config, modules=manager.modules, today=lambda: TODAY))
    transaction = recovered.audit(tx_id=tx_id)["transaction"]
    assert moved.id in {item["id"] for item in recovered.dream_digest()["pending"]}
    assert document(recovered, source).pinned == "core"
    if external_conflict:
        assert transaction["state"] == "conflict" and transaction["conflicts"] == {target.rel_path: target_hash}
        assert document(recovered, target).content_hash == target_hash
        assert document(recovered, later).topics == (source.id,)
    else:
        assert transaction["state"] == "committed"
        assert document(recovered, later).topics == (target.id,)


def test_restart_and_copy_preserve_review_progress(manager, tmp_path):
    drawer = topic(manager, "待迁移抽屉")
    child = detail(manager, "待核对移出", topics=[drawer.id])
    manager.dream_finish(processed={drawer.id: drawer.content_hash, child.id: child.content_hash}, guide_version=manager.dream_digest()["skill"]["version"])
    change_on_disk(manager, child, topics=[])
    writer = manager.writer
    request = {"summary":"恢复测试", "keywords":["恢复"], "title": "已写入的版本", "content": "旧收据", "request_id": "saved"}
    saved = writer.write("create", **request)
    writer.indexer.record_usage([child.id], "read_open", now=datetime(2026, 12, 4, tzinfo=UTC))
    pending_request = {"summary":"恢复测试", "keywords":["恢复"], "title": "中断的新建", "content": "等待恢复", "request_id": "pending"}

    def interrupt(phase, *_):
        if phase == "prepared":
            raise InterruptedError("prepared before restart")

    writer.store.checkpoint = interrupt
    with pytest.raises(InterruptedError):
        writer.write("create", **pending_request)
    with closing(writer.store.connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        tx_id, manifest = connection.execute("SELECT tx_id, manifest FROM mutation_log WHERE state='prepared'").fetchone()
        usage = connection.execute("SELECT * FROM usage_events").fetchall()
    reopened = MemoryManager(Writer(writer.config, modules=manager.modules, today=lambda: TODAY))
    assert reopened.writer.write("create", **request) == saved
    assert reopened.writer.write("create", **pending_request).tx_id == tx_id
    assert reopened.audit(tx_id=tx_id)["transaction"]["state"] == "committed"
    with closing(reopened.writer.store.connect()) as connection:
        assert connection.execute("SELECT value FROM meta_state WHERE key='index_format'").fetchone() == (str(INDEX_FORMAT),)
        assert connection.execute("SELECT * FROM usage_events").fetchall() == usage
    pending = {row["id"] for row in reopened.dream_digest()["pending"]}
    assert child.id in pending and drawer.id not in pending
    copy_config = load_config(copy_profile(writer.config.path, tmp_path / "copy"))
    copied = MemoryManager(Writer(copy_config, modules=manager.modules, today=lambda: TODAY))
    copied.writer.rebuild()
    assert {row["id"] for row in copied.dream_digest()["pending"]} == pending


def test_audit_reports_dangling_virtual_cycles_and_scoped_git_changes(manager, monkeypatch):
    repo = manager.writer.root.parent
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    (repo / "outside.txt").write_text("excluded by pathspec", encoding="utf-8")
    old = detail(manager, "旧版", note_refs=["不存在.md"])
    a = detail(manager, "分支甲", updates=[old.id])
    b = detail(manager, "分支乙", updates=[old.id], extends=["missing_relation"])
    loop = detail(manager, "成环")
    # Simulate an existing loop imported from Markdown.
    path = manager.writer.root / loop.rel_path
    path.write_bytes(patch_frontmatter(path.read_bytes(), {"updates": [loop.id]}))
    orphan = detail(manager, "虚拟抽屉", topics=["missing_topic"])
    external = manager.writer.root / "00_Topics" / "旧错填.md"
    external.parent.mkdir()
    external.write_text(f"---\nid: external_topic\ntopics: [{old.id}]\n---\n原文", encoding="utf-8")
    (manager.writer.root / "新开放目录").mkdir()
    (manager.writer.root / ".obsidian").mkdir()

    matches = manager.list_modules()
    assert "新开放目录" in matches["folders"] and ".obsidian" not in matches["folders"]
    assert len(matches["modules"]) == 8
    assert manager.audit()["git"] == {"available": False, "entries": []}
    subprocess.run(["git", "init", "-q", str(manager.writer.root)], check=True)
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo))
    audit = manager.audit()
    assert audit["git"]["available"] and audit["git"]["entries"]
    assert all("outside.txt" not in row["path"] for row in audit["git"]["entries"])
    assert audit["virtual_topics"] == [{"id": "missing_topic", "child_ids": [orphan.id]}]
    assert orphan.id in audit["orphan_details"]
    assert {"src_id": b.id, "dst_id": "missing_relation", "rel_type": "extends"} in audit["dangling_relations"]
    assert audit["missing_note_refs"] == [{"node_id": old.id, "path": "不存在.md"}]
    assert any(issue["code"] == "topic_nesting_forbidden" for issue in audit["index_issues"])
    assert audit["evolution_cycles"] == [[loop.id]]
    assert {item["id"] for item in audit["evolution_branches"][0]["latest_candidates"]} == {a.id, b.id}


def test_first_dream_can_finish_after_bundled_guide_upgrade(manager, monkeypatch):
    item = detail(manager, "跨版本整理")
    first = manager.dream_digest()
    original = first["skill"]
    monkeypatch.setattr("echomemo.dreaming.default_text", lambda: "升级后的默认指南")
    second = manager.dream_digest()
    assert second["skill"]["version"] != original["version"]
    assert first["progress"] == second["progress"]
    processed = {item.id: item.content_hash}
    with pytest.raises(WriteError, match="Unknown guide_version"):
        manager.dream_finish(processed=processed, guide_version="0" * 64)
    assert manager.dream_digest()["progress"] == first["progress"]
    manager.dream_finish(processed=processed, guide_version=original["version"])
    with closing(manager.writer.indexer.connect()) as db:
        assert db.execute("SELECT version, body FROM dream_finishes JOIN dream_guides "
                          "ON guide_version=version").fetchall() == [(original["version"], original["text"])]
        assert db.execute("SELECT count(*) FROM dream_guides").fetchone()[0] == 2


def test_dream_day_is_explicit_and_pending_counts_deduplicate_across_topics(manager):
    a, b = topic(manager, "甲"), topic(manager, "乙")
    child = detail(manager, "共同经历", topics=[a.id, b.id])
    orphan = detail(manager, "孤儿")
    digest = manager.dream_digest()
    assert digest["progress"] == dict(last_day=None, days_ago=None, pending=4)
    assert {n["id"] for n in digest["pending"]} == {a.id,b.id,child.id,orphan.id}
    manager.dream_finish(processed={child.id: child.content_hash}, guide_version=manager.dream_digest()["skill"]["version"])
    assert manager.dream_digest()["progress"]["pending"] == 3
    change_on_disk(manager, child, importance=5 if document(manager, child).importance != 5 else 2)
    manager.writer.today = lambda: date(2026, 12, 7)
    with pytest.raises(WriteError, match="Re-read"):
        manager.dream_finish(processed={child.id:child.content_hash, a.id:a.content_hash}, guide_version=manager.dream_digest()["skill"]["version"])
    assert manager.dream_digest()["progress"] == dict(last_day="2026-12-04", days_ago=3, pending=4)


@pytest.mark.parametrize("layer", ["L_topic", "L_detail"])
@pytest.mark.parametrize("bad", [dict(summary=" "), dict(keywords=[]), dict(content="# 只有标题")])
def test_required_memory_fields(manager, layer, bad):
    fields = dict(summary="摘要", keywords=["关键词"], content="正文") | bad
    with pytest.raises(WriteError) as error:
        manager.writer.write("create", layer=layer, title="缺项", **fields)
    assert error.value.code == "missing_fields"
