from contextlib import closing
from datetime import datetime, time, timedelta
import os
from pathlib import Path
from time import monotonic, sleep

import pytest

from echomemo.briefing import read_offline_cache
from echomemo.cli import main
from echomemo.config import load_config
from echomemo.indexer import Indexer
from echomemo.modules import ModuleRegistry, load_modules
from echomemo.service import EchoMemoService
from echomemo.watcher import MemoryWatcher
from echomemo.writer import Writer


PROJECT = Path(__file__).resolve().parents[1]


@pytest.fixture
def library(tmp_path, role_config_path):
    return load_config(role_config_path(tmp_path, vault=True)), ModuleRegistry.load(PROJECT / "modules.toml")


def _markdown(root, relative, metadata, body="A small test note.\n"):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(f"---\n{metadata.strip()}\n---\n{body}".encode("utf-8"))
    return path


def test_metadata_scan_only_opens_changed_paths_and_clears_removed_errors(library, monkeypatch):
    index = Indexer(*library)
    _markdown(index.root, "02_Notes/kept.md", "id: kept")
    moved = _markdown(index.root, "02_Notes/old.md", "id: moved")
    error = _markdown(index.root, "02_Notes/error.md", "id: [")
    first = index.reconcile()
    assert first.issues == 1
    error.unlink()
    moved.rename(moved.with_name("new.md"))
    opened = []
    read = index._read_file

    def track(relative, previous, force_hash):
        opened.append(relative)
        return read(relative, previous, force_hash)

    monkeypatch.setattr(index, "_read_file", track)
    assert index.reconcile().issues == 0
    assert set(opened) == {"02_Notes/error.md", "02_Notes/new.md", "02_Notes/old.md"}
    opened.clear()
    assert index.reconcile().indexed == 0 and not opened
    with index.snapshot() as db:
        assert dict(db.execute("SELECT node_id,rel_path FROM nodes")) == {
            "kept": "02_Notes/kept.md", "moved": "02_Notes/new.md",
        }


def test_open_folders_track_group_pin_and_stable_id(library):
    index = Indexer(*library)
    topic = _markdown(
        index.root, "00_topics/drawer.md",
        "id: topic\nlayer: L_detail\ngroup: Hobbies\npinned: core\ntopics: [should_be_ignored]",
        "## 当前态势\n- 最新内容\n",
    )
    initial = _markdown(
        index.root, "04_Games/lab.md",
        "id: stable\nlayer: L_detail\npinned: pinned\ntopics: [topic]",
        "## Section\nquartz observation\n",
    )
    _markdown(index.root, ".obsidian/hidden.md", "id: hidden")
    _markdown(index.root, "04_Games/.private/hidden.md", "id: nested_hidden")
    before = index.reconcile()

    assert before.indexed == 2
    with index.snapshot() as db:
        assert db.execute(
            "SELECT node_id, folder, layer, topic_group, pinned FROM nodes ORDER BY node_id"
        ).fetchall() == [
            ("stable", "04_Games", "L_detail", "", "pinned"),
            ("topic", "00_topics", "L_topic", "Hobbies", "core"),
        ]
        assert db.execute("SELECT child_id, topic_id FROM node_topics").fetchall() == [("stable", "topic")]
        assert set(db.execute("SELECT code FROM index_issues WHERE rel_path=?", (topic.relative_to(index.root).as_posix(),))) >= {
            ("topic_nesting_forbidden",), ("layer_folder_mismatch",),
        }
        assert db.execute("SELECT snapshot FROM nodes WHERE node_id='topic'").fetchone() == ("最新内容",)
    assert [hit.node_id for hit in index.search("quartz")] == ["stable"]

    target = index.root / "阅读记录" / "renamed.md"
    target.parent.mkdir()
    initial.rename(target)
    moved = index.reconcile([target])
    assert moved.index_revision > before.index_revision
    assert index.reconcile([target], force_hash=True).index_revision == moved.index_revision
    with index.snapshot() as db:
        assert db.execute("SELECT rel_path, folder FROM nodes WHERE node_id='stable'").fetchone() == (
            "阅读记录/renamed.md", "阅读记录",
        )
        assert db.execute("SELECT substr(body_markdown,start_offset+1,end_offset-start_offset) FROM node_sections JOIN nodes USING(node_id) WHERE node_id='stable'").fetchone() == (
            "## Section\nquartz observation\n",
        )

    # A forced reconciliation repairs an edit whose size and mtime are unchanged.
    before_edit = target.stat()
    target.write_bytes(target.read_bytes().replace(b"quartz", b"cobalt"))
    os.utime(target, ns=(before_edit.st_atime_ns, before_edit.st_mtime_ns))
    assert index.reconcile(force_hash=True).index_revision > moved.index_revision
    assert not index.search("quartz")
    assert [hit.node_id for hit in index.search("cobalt")] == ["stable"]

    target.unlink()
    index.reconcile([target])
    assert not index.search("cobalt")


def test_index_revision_and_fts_publish_in_one_snapshot(library):
    producer = Indexer(*library)
    reader = Indexer(*library)
    topic = _markdown(
        producer.root, "00_Topics/drawer.md", "id: topic\ntitle: 星轨花园",
        "A note about UTF-8 and C++.",
    )
    first = producer.reconcile()
    with reader.snapshot() as old:
        assert reader.revisions(connection=old)[0] == first.index_revision
        assert [hit.node_id for hit in reader.search("星轨花园", connection=old)] == ["topic"]
        topic.write_bytes(topic.read_bytes().replace("星轨花园".encode(), "月海花园".encode()))
        changed = producer.reconcile([topic], force_hash=True)
        assert changed.index_revision != first.index_revision
        assert reader.revisions(connection=old)[0] == first.index_revision
        assert [hit.node_id for hit in reader.search("星轨花园", connection=old)] == ["topic"]
        assert reader.revisions()[0] == changed.index_revision
        assert [hit.node_id for hit in reader.search("月海花园")] == ["topic"]
        assert [hit.node_id for hit in reader.search("星轨花园", connection=old)] == ["topic"]
    assert [hit.node_id for hit in reader.search('UTF-8 C++ "no-such-token"')] == ["topic"]
    assert reader.search('UTF-8 C++ "no-such-token"')[0].broad_match


def test_case_only_rename_keeps_physical_spelling(library):
    index = Indexer(*library)
    original = _markdown(index.root, "04_Games/NOTE.md", "id: stable")
    index.reconcile()

    # Use an intermediate path so the rename works on case-insensitive volumes.
    intermediate = original.rename(original.with_suffix(".tmp"))
    renamed = intermediate.rename(original.with_name("Note.md"))
    index.reconcile([renamed])
    with index.snapshot() as db:
        assert db.execute("SELECT node_id, rel_path FROM nodes").fetchall() == [("stable", "04_Games/Note.md")]
        assert not db.execute("SELECT 1 FROM index_issues WHERE code='duplicate_id'").fetchall()


@pytest.mark.skipif(os.name != "nt", reason="Windows 路径大小写别名")
def test_windows_publish_and_reconcile_preserve_actual_nested_path(library):
    config, registry = library
    index = Indexer(config, registry)
    (index.root / "04_GaMes" / "DeEp").mkdir(parents=True)
    if not (index.root / "04_games" / "deep").is_dir():
        pytest.skip("测试目录区分大小写")

    states = []

    def publication_state(phase, tx_id, _path):
        if phase not in {"file_replaced", "published"}:
            return
        with index.snapshot() as db:
            status = db.execute("SELECT state FROM mutation_log WHERE tx_id=?", (tx_id,)).fetchone()[0]
            paths = [row[0] for row in db.execute("SELECT rel_path FROM nodes")]
            receipts = db.execute("SELECT COUNT(*) FROM write_receipts").fetchone()[0]
        states.append((phase, status, paths, receipts))

    writer = Writer(config, indexer=index, checkpoint=publication_state)
    arguments = dict(summary="记录摘要", keywords=["记录词"], node_id="stable", folder="04_games", sub_folder="deep", title="Note",
                     content="quartz observation", request_id="create-at-actual-path")
    initial_path = "04_GaMes/DeEp/Note.md"
    result = writer.write("create", **arguments)
    assert result.rel_path == initial_path
    assert states == [("file_replaced", "prepared", [], 0), ("published", "committed", [initial_path], 1)]
    assert writer.transaction_status(result.tx_id)["paths"] == [initial_path]
    assert writer.write("create", **arguments).rel_path == initial_path

    directory = index.root / "04_GaMes"
    intermediate = directory.rename(index.root / "rename.tmp")
    intermediate.rename(index.root / "04_games")
    actual = index.root / "04_games/DeEp/Note.md"
    old_stat = actual.stat()
    actual.write_bytes(actual.read_bytes().replace(b"quartz", b"cobalt"))
    os.utime(actual, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))

    # 仅提供过时的目录和文件拼写，同时保留相同长度与修改时间。
    updated = writer.reconcile(["04_GaMes/deep/NOTE.md"])
    with index.snapshot() as db:
        assert db.execute("SELECT node_id, rel_path, folder FROM nodes").fetchall() == [
            ("stable", "04_games/DeEp/Note.md", "04_games"),
        ]
        assert not db.execute("SELECT 1 FROM index_issues").fetchall()
    assert not index.search("quartz")
    assert [hit.node_id for hit in index.search("cobalt")] == ["stable"]
    restarted = Writer(config, modules=registry)
    assert restarted.reconcile().index_revision == updated.index_revision
    with restarted.read_snapshot() as db:
        assert db.execute("SELECT rel_path FROM nodes").fetchone() == ("04_games/DeEp/Note.md",)


def test_parser_upgrade_replaces_derived_state_without_touching_documents_or_history(library):
    config, registry = library
    with EchoMemoService(config, registry) as service:
        topic = service.memory_write(
            "create", summary="topic_one_two", keywords=["记录词"], node_id="topic", layer="L_topic", title="Topic", pinned="pinned",
            request_id="keep-existing-receipt",
            content="topic_one_two\n\n## 当前态势\nstate_one_two\n\n## 参考\n"
                    "Obsidian: [[external]]；[[linked]] then Obsidian: [[missing]].",
        )
        linked = service.memory_write("create", summary="记录摘要", keywords=["记录词"], node_id="linked", title="Linked", content="linked body")
        (config.memory.vault_dir / "external.md").write_text("external fixture", encoding="utf-8")
        service.writer.reconcile()
        service.memory_read("linked")
        service.memory_recall(queries=["linked body"])
        assert "state_one_two" in service.memory_boot()
        assert read_offline_cache(config, registry).cached
        index = service.indexer
        paths = [index.root / item["rel_path"] for item in [topic, linked]]
        before_documents = {path: path.read_bytes() for path in paths}

        with closing(index.connect()) as db:
            db.execute("INSERT INTO dream_processed VALUES ('linked', ?)", (linked["content_hash"],))
            # 模拟同一表结构里的旧解析结果和仍可通过原有校验的 Boot 缓存。
            db.execute("UPDATE meta_state SET value='old-signature' WHERE key='parse_signature'")
            db.execute("UPDATE nodes SET summary='legacyonly', snapshot='legacyonly' WHERE node_id='topic'")
            db.execute("UPDATE nodes_fts SET summary_snapshot_seg='legacyonly' WHERE node_id='topic'")
            db.execute("DELETE FROM node_relations WHERE rel_type='wikilink'")
            db.execute("INSERT INTO vault_refs VALUES ('topic', 'linked.md', 0)")
        assert [hit.node_id for hit in index.search("legacyonly")] == ["topic"]
        assert read_offline_cache(config, registry) is None
        before_revision, before_usage = index.revisions()

    tables = (
        "usage_events", "write_receipts", "mutation_log", "dream_processed",
    )

    def operational_state():
        with index.snapshot() as db:
            return {table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables}

    before_state = operational_state()
    with EchoMemoService(config, registry) as upgraded:
        revisions = upgraded.indexer.revisions()
        assert revisions == (before_revision + 1, before_usage)
        assert not upgraded.indexer.search("legacyonly")
        assert [hit.node_id for hit in upgraded.indexer.search("state_one_two")] == ["topic"]
        read = upgraded.memory_read("topic", record_usage=False)
        assert read["summary"] == "topic_one_two"
        assert read["snapshot"] == "state_one_two"
        assert [link["id"] for link in read["wikilinks"]] == ["linked"]
        incoming = upgraded.memory_read("linked", record_usage=False)["linked_from"]
        assert [link["id"] for link in incoming] == ["topic"]
        assert upgraded.manager.audit()["missing_note_refs"] == [{"node_id": "topic", "path": "missing.md"}]
        assert "state_one_two" in upgraded.memory_boot()
        assert read_offline_cache(config, registry).cached
    assert operational_state() == before_state
    assert {path: path.read_bytes() for path in paths} == before_documents


def test_declarative_module_change_refreshes_recall_and_boot(library):
    config, _ = library
    module_file = config.path.with_name("modules.toml")
    module_file.write_text('[modules.project]\ndynamic_headings = ["Before"]\n', encoding="utf-8")
    with EchoMemoService(config, load_modules(config)) as service:
        service.memory_write("create", summary="记录摘要", keywords=["记录词"], node_id="topic",
                             layer="L_topic", module_type="project", title="Topic", pinned="pinned",
                             content="## Before\npreviousnote\n## After\ncurrentnote")
        assert "previousnote" in service.memory_boot()
        before = service.indexer.revisions()
        hit, = service.memory_recall(queries=["currentnote"], record_usage=False, explain=True)["hits"]
        assert hit["explanation"]["query"]["fields"] == ["body"]

    module_file.write_text('[modules.project]\ndynamic_headings = ["After"]\n', encoding="utf-8")
    updated = load_modules(config)
    assert read_offline_cache(config, updated) is None
    with EchoMemoService(config, updated) as service:
        hit, = service.memory_recall(queries=["currentnote"], record_usage=False, explain=True)["hits"]
        assert hit["id"] == "topic"
        assert hit["explanation"]["query"]["fields"] == ["summary_snapshot_headings", "body"]
        assert service.memory_read("topic", record_usage=False)["snapshot"] == "currentnote"
        assert "currentnote" in service.memory_boot()
        current = service.indexer.revisions()
        assert current == (before[0] + 1, before[1])
    assert "currentnote" in read_offline_cache(config, load_modules(config)).text
    with EchoMemoService(config, load_modules(config)) as restarted:
        assert restarted.indexer.revisions() == current


def test_touch_invalidates_boot_only_when_fallback_activity_day_changes(library):
    index = Indexer(*library)
    dated = _markdown(index.root, "04_Games/dated.md", "id: dated\ndate: 2000-01-01")
    undated = _markdown(index.root, "04_Games/undated.md", "id: undated")
    timezone = index.config.memory.timezone
    first_day = datetime.now(timezone).date() - timedelta(days=2)

    def touch(path, day, hour):
        timestamp = datetime.combine(day, time(hour), tzinfo=timezone).timestamp()
        os.utime(path, (timestamp, timestamp))

    touch(dated, first_day, 8)
    touch(undated, first_day, 8)
    before = index.reconcile()
    touch(dated, first_day + timedelta(days=1), 8)
    touch(undated, first_day, 20)
    assert index.reconcile([dated, undated]).index_revision == before.index_revision

    touch(undated, first_day + timedelta(days=1), 8)
    changed = index.reconcile([undated])
    assert changed.index_revision == before.index_revision + 1
    assert changed.indexed == 0


def test_rebuild_requires_explicit_config(capsys):
    assert main(["rebuild"]) == 1
    assert "Select a role" in capsys.readouterr().err


def test_watcher_reconciles_new_and_moved_custom_folders(library):
    index = Indexer(*library)
    writer = Writer(index.config, indexer=index)
    watcher = MemoryWatcher(index.root, writer.reconcile, debounce_seconds=0.03, rescan_seconds=60.0)

    def wait_for_folder(expected):
        deadline = monotonic() + 8.0
        while monotonic() < deadline:
            with index.snapshot() as db:
                folders = db.execute("SELECT folder FROM nodes WHERE node_id='watched'").fetchall()
            if folders == expected:
                return
            sleep(0.03)
        assert folders == expected

    watcher.start()
    try:
        source = _markdown(index.root, "04_Games/deep/watched.md", "id: watched\npinned: false")
        wait_for_folder([("04_Games",)])
        new_folder = index.root / "Other"
        source.parents[1].rename(new_folder)
        wait_for_folder([("Other",)])
        renamed = new_folder.rename(index.root / "rename.tmp").rename(index.root / "OTHER")
        wait_for_folder([("OTHER",)])
        (renamed / "deep" / source.name).unlink()
        wait_for_folder([])
    finally:
        watcher.stop()


def test_calendar_warning_expires_without_rewriting_markdown(library, monkeypatch):
    from echomemo import indexer
    index = Indexer(*library)
    _markdown(index.root, "00_Topics/later.md", "id: later\nlayer: L_topic\ndate: 2031-01-02")
    class Clock(datetime):
        day_number = 1

        @classmethod
        def now(cls, tz=None):
            return cls(2031, 1, cls.day_number, tzinfo=tz)

    monkeypatch.setattr(indexer, "datetime", Clock)
    index.reconcile()
    def warnings():
        with index.snapshot() as db:
            return list(db.execute("SELECT detail FROM index_issues WHERE detail='future_date'"))
    assert warnings() == [("future_date",)]
    before = index.revisions()
    Clock.day_number = 2
    index.reconcile([])
    assert not warnings() and index.revisions() != before


def test_concurrent_save_retries_once_and_rejects_continued_churn(library, monkeypatch):
    from echomemo import indexer
    index = Indexer(*library)
    path = _markdown(index.root, "02_Notes/change.md", "id: note")
    original = indexer._disk_identity
    calls = 0

    def changed_once(info):
        nonlocal calls
        calls += 1
        return () if calls == 1 else original(info)

    monkeypatch.setattr(indexer, "_disk_identity", changed_once)
    assert index._read_file(path.relative_to(index.root).as_posix(), None, True)[0] == path.read_bytes()
    assert calls > 3
    sequence = iter(range(4))
    monkeypatch.setattr(indexer, "_disk_identity", lambda info: next(sequence))
    with pytest.raises(indexer.IndexErrorState, match="changed during indexing"):
        index._read_file(path.relative_to(index.root).as_posix(), None, True)


def test_concurrent_save_retries_if_path_disappears_after_read(library, monkeypatch):
    from echomemo import indexer

    index = Indexer(*library)
    path = _markdown(index.root, "02_Notes/change.md", "id: note")
    index.reconcile()
    replacement = path.read_bytes().replace(b"id: note", b"id: replacement")
    real_fstat = indexer.os.fstat
    real_stat = Path.stat
    opened = 0
    interrupted = False

    def fstat(descriptor):
        nonlocal opened
        opened += 1
        return real_fstat(descriptor)

    def stat(file, *args, **kwargs):
        nonlocal interrupted
        if file == path and opened == 2 and not interrupted:
            interrupted = True
            path.write_bytes(replacement)
            raise FileNotFoundError(path)
        return real_stat(file, *args, **kwargs)

    monkeypatch.setattr(indexer.os, "fstat", fstat)
    monkeypatch.setattr(Path, "stat", stat)
    raw, _ = index._read_file(path.relative_to(index.root).as_posix(), None, True)
    assert interrupted and raw == replacement
