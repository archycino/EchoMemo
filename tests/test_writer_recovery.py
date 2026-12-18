from contextlib import closing
from dataclasses import asdict, replace
from datetime import date
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time

import pytest

from echomemo.config import FolderPolicy, load_config
from echomemo.indexer import Indexer
from echomemo.markdown import parse_markdown
from echomemo.modules import ModuleRegistry
from echomemo.recovery import LibraryStateError
from echomemo.writer import WriteError, Writer


PROJECT = Path(__file__).resolve().parents[1]
MODULES = PROJECT / "modules.toml"
TODAY = date(2026, 12, 4)
WORKER = """
from dataclasses import asdict
from datetime import date
import json
import os
from pathlib import Path
import sys
import time

from echomemo.config import load_config
from echomemo.modules import ModuleRegistry
from echomemo.writer import WriteError, Writer

config_path, modules_path, payload = sys.argv[1:]
options = json.loads(payload)
phase = options.pop("phase", None)
ready = options.pop("ready", None)
go = options.pop("go", None)
mode = options.pop("mode")

def crash(current, tx_id, path):
    if current == phase:
        os._exit(71)

writer = Writer(load_config(config_path), modules=ModuleRegistry.load(modules_path),
                today=lambda: date(2026, 12, 4), checkpoint=crash)
if ready:
    Path(ready).touch()
    deadline = time.monotonic() + 30
    while not Path(go).exists():
        if time.monotonic() >= deadline:
            raise RuntimeError("Timed out waiting at the test barrier")
        time.sleep(0.01)
try:
    if mode == "batch":
        output = writer.batch_patch_frontmatter(**options)
    else:
        output = asdict(writer.write(mode, **options))
except WriteError as error:
    output = error.as_dict()
print(json.dumps(output))
"""


@pytest.fixture
def sandbox(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path / "profile", vault=True))
    return config, ModuleRegistry.load(MODULES)


def make_writer(sandbox, **kwargs):
    config, modules = sandbox
    return Writer(config, modules=modules, today=lambda: TODAY, **kwargs)


def child_args(config_path, **payload):
    return [sys.executable, "-c", WORKER, str(config_path), str(MODULES), json.dumps(payload)]


def abrupt_exit(config_path, phase, mode, **payload):
    process = subprocess.run(child_args(config_path, phase=phase, mode=mode, **payload),
                             capture_output=True, text=True, timeout=35)
    assert process.returncode == 71, process.stderr


def prepared_tx(writer):
    with closing(writer.store.connect()) as db:
        row = db.execute("SELECT tx_id, state FROM mutation_log WHERE state='prepared'").fetchall()
    assert len(row) == 1
    return row[0][0]


def test_write_open_folders_and_preserve_body_bytes(sandbox):
    config, modules = sandbox
    config = replace(config, folders={
        "04_games": FolderPolicy(id_prefix="game_", monthly_archive=True, protect_shrink=True),
    })
    writer = make_writer((config, modules))
    topic = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", layer="L_topic", group="测试组", pinned="core", title="测试抽屉")
    assert (topic.layer, topic.folder, topic.pinned) == ("L_topic", "00_Topics", "core")
    assert re.fullmatch(r"m[0-9]{9}", topic.id)
    body = "Exact content with enough words to protect from shrinking."
    detail = writer.write("create", summary="记录摘要", keywords=["记录词"], folder="04_Games", title="测试记忆", pinned="pinned",
                          date="2026-11-30..2026-12-02", topics=[topic.id], content=body)
    assert (detail.layer, detail.folder, detail.pinned) == ("L_detail", "04_Games", "pinned")
    assert re.fullmatch(r"m[0-9]{9}", detail.id)
    assert detail.rel_path == "04_Games/2026-12/2026-12-02 测试记忆.md"
    unconfigured = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", folder="阅读摘录", sub_folder="故事", title="摘录")
    assert unconfigured.rel_path == "阅读摘录/故事/摘录.md"
    assert re.fullmatch(r"m[0-9]{9}", unconfigured.id)
    with pytest.raises(WriteError, match="lifecycle"):
        writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", title="Invalid status", status="pinned")
    implicit = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", title="默认归档")
    assert implicit.rel_path == "03_Journal/2026-12/2026-12-04 默认归档.md"

    with pytest.raises(WriteError, match="allow_shrink"):
        writer.write("update", node_id=detail.id, expected_hash=detail.content_hash, content="short")
    result = writer.write("update", node_id=detail.id, expected_hash=detail.content_hash,
                          content="short", allow_shrink=True, pinned="false")
    assert result.pinned == "false"
    with pytest.raises(WriteError) as mismatch:
        writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", folder="04_Games", layer="L_topic", title="不可写")
    assert mismatch.value.code == "layer_folder_mismatch"
    for forbidden in (".obsidian", "../escape", "CON", "C:root", "trailing."):
        with pytest.raises(WriteError) as invalid:
            writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", folder=forbidden, title="不可写")
        assert invalid.value.code == "invalid_path"

    sample = writer.root / "01_Profiles/旧样本.md"
    sample.parent.mkdir()
    original_body = "两行 CRLF\r\n原样留存\r\n".encode()
    sample.write_bytes(b"\xef\xbb\xbf---\r\nid: old_pin\r\nlayer: L_detail\r\npinned: core\r\n# preserve this\r\n---\r\n" + original_body)
    old_hash = sha256(sample.read_bytes()).hexdigest()
    changed = writer.patch_metadata("old_pin", {"summary": "保真", "keywords": ["保真"]}, expected_hash=old_hash)
    raw = sample.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf---\r\n") and raw.endswith(original_body)
    assert b"# preserve this\r\n" in raw and b"layer: L_detail\r\n" in raw and b"pinned: core\r\n" in raw
    assert changed.pinned == "core"
    external = raw.replace(b"CRLF", b"EDIT")
    before = sample.stat()
    sample.write_bytes(external)
    os.utime(sample, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(WriteError) as collision:
        writer.patch_metadata("old_pin", {"summary": "不覆盖"}, expected_hash=changed.content_hash)
    assert collision.value.code == "conflict"
    assert collision.value.current_hash == sha256(external).hexdigest() and sample.read_bytes() == external


def test_legacy_local_body_edits_keep_untouched_missing_fields_and_exact_bytes(sandbox):
    writer = make_writer(sandbox)
    path = writer.root / "02_Notes" / "legacy.md"
    path.parent.mkdir(exist_ok=True)
    original = (b"\xef\xbb\xbf---\r\nid: legacy\r\nlayer: L_detail\r\nunknown: keep # exact\r\n"
                b"updated: 2026-12-03\r\n---\r\nFirst line.\r\nSecond line.\r\n")
    path.write_bytes(original)
    append = writer.write("append", node_id="legacy", expected_hash=sha256(original).hexdigest(), content="Third line.\n")
    appended = original.replace(b"updated: 2026-12-03", b"updated: '2026-12-04'") + b"Third line.\r\n"
    assert path.read_bytes() == appended
    assert set(append.warnings) >= {"missing_summary", "missing_keywords"}
    patch = writer.write("patch", node_id="legacy", expected_hash=append.content_hash,
                         old_text="Second line.", new_text="Changed line.")
    edited = appended.replace(b"Second line.", b"Changed line.")
    assert path.read_bytes() == edited
    for arguments in (dict(mode="update", content="Whole replacement."), dict(mode="update", summary=""),
                      dict(mode="patch", old_text="First line.\nChanged line.\nThird line.", new_text="# Heading only")):
        with pytest.raises(WriteError) as missing:
            writer.write(node_id="legacy", expected_hash=patch.content_hash, **arguments)
        assert missing.value.code == "missing_fields" and path.read_bytes() == edited


@pytest.mark.parametrize("mode", ["patch", "update", "append"])
def test_new_body_cannot_become_the_frontmatter_of_a_plain_note(sandbox, mode):
    writer = make_writer(sandbox)
    path = writer.root / "02_Notes" / "plain.md"
    path.parent.mkdir(exist_ok=True)
    body = b"" if mode == "append" else b"Original.\r\n"
    original = b"\xef\xbb\xbf" + body
    path.write_bytes(original)
    example = "---\nstatus: archived\n---\nThis is a literal YAML example.\n"
    edit = dict(old_text="Original.\n", new_text=example) if mode == "patch" else dict(content=example)
    result = writer.write(mode, node_id="note_plain", expected_hash=sha256(original).hexdigest(),
                          summary="Example", keywords=["YAML"], **edit)
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf---")
    doc = parse_markdown(raw, result.rel_path)
    assert doc.status == "active" and doc.body.replace("\r\n", "\n") == example
    with writer.read_snapshot() as db:
        assert db.execute("SELECT status, body_markdown FROM nodes").fetchone() == ("active", doc.body)


def test_detail_rejects_topic_type_and_empty_append(sandbox):
    writer = make_writer(sandbox)
    args = dict(title="A", summary="An example", keywords=["a"], content="Body")
    with pytest.raises(WriteError, match="module_type"):
        writer.write("create", module_type="project", **args)
    saved = writer.write("create", **args)
    for mode, edit in (("append", dict(content="  \r\n")), ("update", dict(module_type="project"))):
        with pytest.raises(WriteError):
            writer.write(mode, node_id=saved.id, expected_hash=saved.content_hash, **edit)
    assert sha256((writer.root / saved.rel_path).read_bytes()).hexdigest() == saved.content_hash


def test_submitted_importance_and_dates_are_checked_in_every_write_path(sandbox):
    writer = make_writer(sandbox)
    saved = writer.write("create", summary="记录摘要", keywords=["记录词"], folder="02_Notes", title="Calendar", importance=1, date="2024-02-29",
                         content="body")
    path = writer.root / saved.rel_path
    original = path.read_bytes()
    invalid_fields = [
        {"importance": 0}, {"importance": 6}, {"importance": True}, {"importance": 2.5},
        {"date": ""}, {"date": "2026-02-29"}, {"date": "2026-12-4"},
        {"date": "first..2026-12-04"}, {"date": "2026-12-04..2026-11-30"},
        {"date": "2026-12-04..2026-12-05..2026-12-06"},
    ]
    for fields in invalid_fields:
        with pytest.raises(WriteError) as create:
            writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", folder="02_Notes", title="Invalid", **fields)
        assert create.value.code == "invalid_metadata"
        with pytest.raises(WriteError) as append:
            writer.write("append", node_id=saved.id, expected_hash=saved.content_hash, content="added", **fields)
        assert append.value.code == "invalid_metadata"
    assert not (path.parent / "Invalid.md").exists() and path.read_bytes() == original

    with pytest.raises(WriteError, match="date must"):
        writer.batch_patch_frontmatter({saved.id: {"date": "2026-01-32"}}, expected_hashes={saved.id: saved.content_hash})
    assert path.read_bytes() == original

    future_range = "9998-12-31..9999-01-01"
    latest = writer.patch_metadata(saved.id, {"importance": 5, "date": future_range}, expected_hash=saved.content_hash)
    doc = parse_markdown(path.read_bytes(), latest.rel_path)
    assert (doc.importance, doc.date, doc.anchor_date) == (5, future_range, "9999-01-01")
    future_project = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", layer="L_topic", title="Future project", module_type="project",
                                  date="9999-01-01")
    future_schedule = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", layer="L_topic", title="Future schedule", module_type="schedule",
                                   date="9999-01-01")
    assert "future_date" in future_project.warnings and "future_date" not in future_schedule.warnings


def test_shrink_comparison_normalizes_both_bodies_but_writes_original_line_endings(sandbox):
    writer = make_writer(sandbox)
    relative = "03_Journal/linebreaks.md"
    path = writer.root / relative
    path.parent.mkdir()
    body = "\na\n" * 10
    disk_body = body.replace("\n", "\r\n").encode()
    raw = b"\xef\xbb\xbf---\r\nid: linebreaks\r\nsummary: Lines\r\nkeywords: [lines]\r\n---\r\n" + disk_body
    path.write_bytes(raw)

    same = writer.write("update", node_id="linebreaks", expected_hash=sha256(raw).hexdigest(), content=body)
    assert path.read_bytes().startswith(b"\xef\xbb\xbf---\r\n")
    assert parse_markdown(path.read_bytes(), relative).body_bytes == disk_body
    assert same.content_hash == sha256(path.read_bytes()).hexdigest()
    shortened = "\r\n" * 19
    with pytest.raises(WriteError) as shrink:
        writer.write("update", node_id="linebreaks", expected_hash=same.content_hash, content=shortened)
    assert shrink.value.code == "journal_shrink"
    assert sha256(path.read_bytes()).hexdigest() == same.content_hash
    threshold = writer.write("update", node_id="linebreaks", expected_hash=same.content_hash, content="a" + "\r" * 20)
    assert parse_markdown(path.read_bytes(), relative).body_bytes == b"a" + b"\r\n" * 20
    assert threshold.content_hash == sha256(path.read_bytes()).hexdigest()


def test_short_ids_preserve_monthly_paths_and_request_replay(sandbox):
    config, modules = sandbox
    config = replace(config, folders={"long": FolderPolicy(id_prefix="x" * 120, monthly_archive=True)})
    today = TODAY
    writer = Writer(config, modules=modules, today=lambda: today)
    request = {"summary":"Same", "keywords":["same"], "content":"Original", "title": "Same title", "request_id": "same-request"}
    first = writer.write("create", **request)
    assert first.id == first.auto_filled["id"]
    assert re.fullmatch(r"m[0-9]{9}", first.id)

    today = date(2027, 1, 1)
    replay = writer.write("create", **request)
    assert replay == first
    second = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", title="Same title", date="2026-12-31..2027-01-01", sub_folder="2027-01")
    assert second.id != first.id
    assert second.rel_path == "03_Journal/2027-01/2027-01-01 Same title.md"
    with pytest.raises(WriteError) as collision:
        writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", title="Same title", date="2027-01-01")
    assert collision.value.code == "conflict"
    with pytest.raises(WriteError) as invalid_date:
        writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", title="Range", date="2027-01-01..2026-12-31")
    assert invalid_date.value.code == "invalid_metadata"

    long = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", title="A" * 150)
    assert re.fullmatch(r"m[0-9]{9}", long.id)
    long_custom = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", folder="Long", title="B" * 150)
    assert re.fullmatch(r"m[0-9]{9}", long_custom.id)
    manual = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", title="Manual", node_id="manual-id")
    assert manual.id == "manual-id" and "id" not in manual.auto_filled
    outside_archive = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", folder="02_Notes", title="Same title")
    assert re.fullmatch(r"m[0-9]{9}", outside_archive.id)


def test_short_id_collision_review_and_rename(sandbox):
    writer = make_writer(sandbox)
    request = "reviewed-create"
    taken = writer._automatic_id(request)
    writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", title="Existing", node_id=taken)
    proposed = writer._automatic_id(request)
    assert proposed != taken
    created = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", title="Original", request_id=request)
    assert created.id == proposed
    renamed = writer.write("update", node_id=created.id, title="Renamed", expected_hash=created.content_hash)
    assert renamed.id == created.id
    assert writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", title="Original", request_id=request) == created


@pytest.mark.parametrize(("old_metadata", "updates", "pin"), [
    ("pinned: pinned\n", {}, "pinned"),
    ("pinned: core\n", {}, "core"),
    ("pinned: false\n", {}, "false"),
    ("pinned: core\n", {"pinned": False}, "false"),
])
def test_status_edit_preserves_pin_unless_explicitly_changed(sandbox, old_metadata, updates, pin):
    writer = make_writer(sandbox)
    relative = "02_Notes/archive.md"
    path = writer.root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = f"---\nid: archive_note\n{old_metadata}---\noriginal body\n".encode()
    path.write_bytes(raw)

    archived = writer.write("update", node_id="archive_note", expected_hash=sha256(raw).hexdigest(),
                            status="archived", **updates)
    saved = path.read_bytes()
    assert f"pinned: {pin}\n".encode() in saved
    document = parse_markdown(saved, relative)
    assert (document.status, document.pinned, document.body_bytes) == ("archived", pin, b"original body\n")
    assert archived.pinned == pin
    assert ("archived_still_pinned" in archived.warnings) == (pin != "false")
    assert writer.transaction_status(archived.tx_id)["response"] == asdict(archived)

    edited = writer.write("update", node_id=archived.id, expected_hash=archived.content_hash, summary="Summary", keywords=["archive"])
    assert "archived_still_pinned" not in edited.warnings


def test_forbid_nesting_and_commit_group_changes_without_touching_body(sandbox):
    writer = make_writer(sandbox)
    with pytest.raises(WriteError) as create:
        writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", layer="L_topic", title="嵌套", topics=["another"])
    assert create.value.code == "topic_nesting_forbidden"
    a = writer.write("create", summary="记录摘要", keywords=["记录词"], layer="L_topic", title="A", content="body A\n")
    b = writer.write("create", summary="记录摘要", keywords=["记录词"], layer="L_topic", title="B", content="body B\n")
    with pytest.raises(WriteError) as edit:
        writer.patch_metadata(a.id, {"topics": [b.id]}, expected_hash=a.content_hash)
    assert edit.value.code == "topic_nesting_forbidden"
    hashes = {a.id: a.content_hash, b.id: b.content_hash}
    with pytest.raises(WriteError) as batch:
        writer.batch_patch_frontmatter({a.id: {"group": "验收"}, b.id: {"topics": [a.id]}}, expected_hashes=hashes)
    assert batch.value.code == "topic_nesting_forbidden"
    assert sha256((writer.root / a.rel_path).read_bytes()).hexdigest() == a.content_hash

    result = writer.batch_patch_frontmatter({a.id: {"group": "验收"}, b.id: {"group": "验收"}},
                                            expected_hashes=hashes)
    for leaf in (a, b):
        doc = parse_markdown((writer.root / leaf.rel_path).read_bytes(), leaf.rel_path)
        assert doc.body == f"body {doc.title}\n" and doc.group == "验收" and not doc.topics
    with writer.read_snapshot() as db:
        assert db.execute("SELECT DISTINCT topic_group FROM nodes").fetchall() == [("验收",)]
    assert writer.transaction_status(result["tx_id"])["state"] == "committed"


def test_create_only_parses_target(sandbox, monkeypatch):
    writer = make_writer(sandbox)
    writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", folder="02_Notes", title="既有条目")
    unindexed = writer.root / "02_Notes" / "新外部条目.md"
    unindexed.write_text("---\nid: unindexed\n---\n正文\n", encoding="utf-8")
    anomalous = writer.root / "02_Notes" / "缺少标识.md"
    anomalous.write_text("# 缺少标识\n", encoding="utf-8")
    writer.reconcile([anomalous])

    parse = writer._parse
    parsed_paths = []

    def track(raw, path):
        parsed_paths.append(path)
        return parse(raw, path)

    monkeypatch.setattr(writer, "_parse", track)
    new = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", folder="02_Notes", title="普通新建")
    assert parsed_paths == [new.rel_path]
    assert re.fullmatch(r"m[0-9]{9}", new.id)


def test_explicit_create_rejects_id_of_new_external_file_before_watcher(sandbox):
    writer = make_writer(sandbox)
    path = writer.root / "02_Notes" / "已有原文.md"
    path.parent.mkdir(exist_ok=True)
    original = "---\nid: clerks\n---\n去北馆领取。\n".encode()
    path.write_bytes(original)

    with pytest.raises(WriteError, match="already in use") as duplicate:
        writer.write("create", node_id="clerks", folder="02_Notes", title="新记录",
                     summary="摘要", keywords=["领取"], content="去南馆领取。")

    assert duplicate.value.code == "conflict"
    assert list(path.parent.iterdir()) == [path]
    assert path.read_bytes() == original
    with writer.indexer.snapshot() as db:
        assert db.execute("SELECT rel_path FROM nodes WHERE node_id='clerks'").fetchall() == [
            ("02_Notes/已有原文.md",),
        ]


def test_lookup_detects_same_timestamp_duplicate_and_follows_unindexed_move(sandbox):
    writer = make_writer(sandbox)
    first = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", folder="02_Notes", node_id="right_id", title="原节点")
    other = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", folder="02_Notes", node_id="other_id", title="另一个节点")
    other_path = writer.root / other.rel_path
    before = other_path.stat()
    other_raw = other_path.read_bytes()
    other_path.write_bytes(other_raw.replace(b"other_id", b"right_id"))
    os.utime(other_path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert (other_path.stat().st_size, other_path.stat().st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    writer.reconcile()
    with pytest.raises(WriteError, match="Duplicate") as duplicate:
        writer.patch_metadata(first.id, {"summary": "避免写入错误节点"}, expected_hash=first.content_hash)
    assert duplicate.value.code == "conflict" and duplicate.value.details["id"] == first.id
    assert sha256((writer.root / first.rel_path).read_bytes()).hexdigest() == first.content_hash

    other_path.write_bytes(other_raw)
    new_dir = writer.root / "新自定义文件夹"
    new_dir.mkdir()
    moved = other_path.rename(new_dir / "移动后.md")
    result = writer.patch_metadata(other.id, {"summary": "保留稳定标识"}, expected_hash=other.content_hash)
    assert result.rel_path == "新自定义文件夹/移动后.md"
    assert parse_markdown(moved.read_bytes(), result.rel_path).id == other.id
    with closing(writer.indexer.connect()) as connection:
        assert connection.execute("SELECT rel_path FROM nodes WHERE node_id=?", (other.id,)).fetchone() == (
            result.rel_path,
        )


def test_shared_root_never_splits_state_and_connection_durability(sandbox):
    config, modules = sandbox
    writer = make_writer(sandbox)
    with closing(writer.store.connect()) as db:
        assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert db.execute("PRAGMA busy_timeout").fetchone() == (5000,)
        assert db.execute("PRAGMA synchronous").fetchone() == (2,)
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    other_database = config.data_dir.parent.parent / "other-project/.data/index.sqlite"
    with pytest.raises(LibraryStateError, match="already uses") as wrong_db:
        Indexer(config, modules, database=other_database)
    assert str(writer.indexer.database) in str(wrong_db.value) and not other_database.exists()
    other_root = writer.root.with_name("other-library")
    other_root.mkdir()
    other_config = replace(config, memory=replace(config.memory, memory_dir=other_root))
    with pytest.raises(LibraryStateError, match="already serves"):
        Indexer(other_config, modules, database=writer.indexer.database)
    writer.indexer.database.unlink()
    with pytest.raises(LibraryStateError, match="is missing"):
        make_writer(sandbox)


@pytest.mark.parametrize("phase", ["file_replaced", "published"])
def test_create_crash_recovers_exact_receipt_across_rebuild(sandbox, phase):
    config, _ = sandbox
    writer = make_writer(sandbox)
    similar = writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", folder="02_Notes", title="重复标题")
    create = dict(summary="记录摘要", keywords=["记录词"], folder="04_Games", title="重复标题", content="已保存", request_id="req-crash",
                  status="archived", pinned="pinned")
    abrupt_exit(config.path, phase, "create", **create)
    assert (writer.root / "04_Games/重复标题.md").is_file()
    if phase == "file_replaced":
        tx_id = prepared_tx(writer)
        assert writer.store.receipt("req-crash") is None
    else:
        tx_id = writer.store.receipt("req-crash")[1]["tx_id"]
    recovered = make_writer(sandbox)
    receipt = recovered.store.receipt("req-crash")[1]
    recovered.rebuild()
    first = recovered.write("create", **create)
    assert asdict(first) == receipt and first.tx_id == tx_id
    assert first.similar_hints[0]["id"] == similar.id
    assert "archived_still_pinned" in first.warnings
    assert recovered.transaction_status(tx_id)["state"] == "committed"
    assert len(list((writer.root / "04_Games").glob("*.md"))) == 1
    with pytest.raises(WriteError) as reused:
        recovered.write("create", **{**create, "content": "另一次写入"})
    assert reused.value.code == "conflict"


def test_create_conflict_reserves_request_even_after_path_moves(sandbox):
    config, _ = sandbox
    writer = make_writer(sandbox)
    request = dict(summary="记录摘要", keywords=["记录词"], folder="04_Games", title="发生冲突", content="原请求", request_id="reserved")
    abrupt_exit(config.path, "file_replaced", "create", **request)
    tx_id = prepared_tx(writer)
    path = writer.root / "04_Games/发生冲突.md"
    external = b"---\nid: external-version\n---\nexternally edited"
    path.write_bytes(external)

    recovered = make_writer(sandbox)
    assert recovered.transaction_status(tx_id)["state"] == "conflict"
    assert path.read_bytes() == external
    renamed = path.with_name("外部另存.md")
    path.rename(renamed)

    for candidate in (request, {**request, "content": "另一请求"}):
        with pytest.raises(WriteError) as replay:
            recovered.write("create", **candidate)
        assert replay.value.code == "conflict" and replay.value.tx_id == tx_id
        assert replay.value.details["conflicts"] == {
            "04_Games/发生冲突.md": sha256(external).hexdigest(),
        }
    assert not path.exists() and renamed.read_bytes() == external


@pytest.mark.parametrize("external_conflict", [False, True])
def test_mid_batch_restart_and_external_conflict(sandbox, external_conflict):
    config, _ = sandbox
    writer = make_writer(sandbox)
    a = writer.write("create", summary="记录摘要", keywords=["记录词"], folder="Readings", title="A", content="A 原文")
    b = writer.write("create", summary="记录摘要", keywords=["记录词"], folder="Readings", title="B", content="B 原文")
    changes = {a.id: {"summary": "首次批量"}, b.id: {"summary": "首次批量"}}
    hashes = {a.id: a.content_hash, b.id: b.content_hash}
    abrupt_exit(config.path, "file_replaced", "batch", changes=changes, expected_hashes=hashes)
    tx_id = prepared_tx(writer)
    a_raw = (writer.root / a.rel_path).read_bytes()
    b_path = writer.root / b.rel_path
    old_b = b_path.read_bytes()
    assert sha256(a_raw).hexdigest() != a.content_hash and sha256(old_b).hexdigest() == b.content_hash
    if external_conflict:
        b_path.write_bytes(old_b.replace("B 原文".encode(), "B 外部编辑".encode()))
        edited_b = b_path.read_bytes()
    recovered = make_writer(sandbox)
    status = recovered.transaction_status(tx_id)
    assert (writer.root / a.rel_path).read_bytes() == a_raw
    with recovered.read_snapshot() as db:
        assert db.execute("SELECT summary FROM nodes WHERE node_id=?", (a.id,)).fetchone() == ("首次批量",)
        if external_conflict:
            assert db.execute("SELECT body_markdown FROM nodes WHERE node_id=?", (b.id,)).fetchone() == ("B 外部编辑",)
        else:
            assert db.execute("SELECT summary FROM nodes WHERE node_id=?", (b.id,)).fetchone() == ("首次批量",)
    if external_conflict:
        assert b_path.read_bytes() == edited_b
        assert status["state"] == "conflict" and status["applied"] == [a.rel_path]
        assert status["conflicts"] == {b.rel_path: sha256(edited_b).hexdigest()}
    else:
        assert status["state"] == "committed" and status["applied"] == [a.rel_path, b.rel_path]


def test_two_processes_conflict_on_same_expected_hash(sandbox, tmp_path):
    config, _ = sandbox
    writer = make_writer(sandbox)
    node = writer.write("create", summary="记录摘要", keywords=["记录词"], folder="04_Games", title="并发测试", content="before")
    go = tmp_path / "go"
    ready = [tmp_path / "ready-one", tmp_path / "ready-two"]
    processes = []
    try:
        for marker, value in zip(ready, ("first", "second"), strict=True):
            args = child_args(config.path, mode="update", ready=str(marker), go=str(go), content=value,
                              node_id=node.id, expected_hash=node.content_hash)
            processes.append(subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        deadline = time.monotonic() + 25
        while not all(marker.exists() for marker in ready):
            assert time.monotonic() < deadline and all(process.poll() is None for process in processes)
            time.sleep(0.01)
        go.touch()
        results = []
        for process in processes:
            output, errors = process.communicate(timeout=30)
            assert process.returncode == 0, errors
            results.append(json.loads(output))
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.communicate()
    winners = [value for value in results if value["ok"]]
    losers = [value for value in results if not value["ok"]]
    assert len(winners) == len(losers) == 1 and losers[0]["code"] == "conflict"
    assert winners[0]["content_hash"] == losers[0]["current_hash"]
    assert sha256((writer.root / node.rel_path).read_bytes()).hexdigest() == winners[0]["content_hash"]


def test_edit_reads_only_target_and_keeps_other_fts_rows(sandbox, monkeypatch):
    writer = make_writer(sandbox)
    target = writer.write("create", summary="记录摘要", keywords=["记录词"], title="目标", content="原文")
    other = writer.write("create", summary="记录摘要", keywords=["记录词"], title="无关", content="其他正文")
    with writer.read_snapshot() as db:
        row = db.execute("SELECT rowid FROM nodes_fts WHERE node_id=?", (other.id,)).fetchone()
    original = Path.open

    def checked(path, *args, **kwargs):
        assert path != writer.root / other.rel_path
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", checked)
    writer.patch_metadata(target.id, {"keywords": ["EchoMemo", "星图笔记"]}, expected_hash=target.content_hash)
    with writer.read_snapshot() as db:
        assert db.execute("SELECT rowid FROM nodes_fts WHERE node_id=?", (other.id,)).fetchone() == row


def test_pending_bytes_and_sections_survive_restart(sandbox):
    from echomemo.service import EchoMemoService

    def interrupt(phase, *_):
        if phase == "prepared":
            raise InterruptedError

    writer = make_writer(sandbox, checkpoint=interrupt)
    body = "# Parent\r\n🙂\r\n## Repeat\r\nＡß\r\n## Repeat\r\nTail"
    request = dict(node_id="nested", title="Nested", summary="Title", keywords=["nested"],
                   content=body, request_id="restart")
    with pytest.raises(InterruptedError):
        writer.write("create", **request)
    tx = prepared_tx(writer)
    with closing(writer.store.connect()) as db, db:
        manifest = json.loads(db.execute("SELECT manifest FROM mutation_log WHERE tx_id=?", (tx,)).fetchone()[0])
        row, = manifest["files"]
        assert set(row) == {"path", "old_hash", "new_hash"}
        raw, = db.execute("SELECT raw FROM originals WHERE hash=?", (row["new_hash"],)).fetchone()
    with EchoMemoService(*sandbox) as service:
        saved = service.writer.write("create", **request)
        assert saved.tx_id == tx and (writer.root / saved.rel_path).read_bytes() == raw
        full = service.memory_read("nested")["body"]
        assert service.memory_read("nested", section_idx=0)["body"] == full
        assert service.memory_read("nested", section_idx=1)["body"] == full[full.index("##"):full.rindex("##")]
        assert service.memory_read("nested", section_idx=2)["body"] == full[full.rindex("##"):]
        with pytest.raises(WriteError, match="More than one"):
            service.memory_read("nested", section="Repeat")
        with service.indexer.snapshot() as db:
            assert db.execute("SELECT value FROM meta_state WHERE key='index_format'").fetchone() == ("9",)
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
