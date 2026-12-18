from pathlib import Path

import pytest

from echomemo import history
from echomemo.config import load_config
from echomemo.errors import WriteError
from echomemo.modules import ModuleRegistry
from echomemo.service import EchoMemoService


@pytest.fixture
def library(tmp_path, role_config_path):
    return load_config(role_config_path(tmp_path / "dev/sample")), ModuleRegistry.load(Path("modules.toml"))


def create(s):
    return s.memory_write("create", node_id="E26", title="铜铃路线", summary="侧门", keywords=["铜铃"], content="周四带纸质凭证。")


def test_round_trip(library):
    with EchoMemoService(*library) as s:
        n = create(s)
        path = s.writer.root / n["rel_path"]
        raw = path.read_bytes()
        args = dict(node_id=n["id"], expected_hash=n["content_hash"], reason="重复草稿", request_id="first")
        moved = s.invoke("memory_manage", dict(action="trash", **args))
        assert s.memory_manage("trash", **args) == moved
        assert not path.exists()
        assert not s.memory_recall(queries=["铜铃路线"])["hits"]
        with pytest.raises(WriteError):
            create(s)
        s.writer.rebuild()
    with EchoMemoService(*library) as s:
        entry = s.memory_manage("trash_list", query="铜铃")["entries"][0]
        key = entry["entry_id"]
        assert "纸质凭证" in s.memory_manage("trash_read", entry_id=key)["markdown"]
        s.memory_manage("trash_restore", entry_id=key, expected_hash=n["content_hash"])
        assert path.read_bytes() == raw
        assert not s.memory_manage("trash_list")["entries"]
    with EchoMemoService(*library) as s:
        assert s.memory_recall(queries=["铜铃路线"])["hits"][0]["id"] == "E26"
        assert s.memory_read("E26")["content_hash"] == n["content_hash"]


@pytest.mark.parametrize("phase", ["prepared", "file_replaced"])
@pytest.mark.parametrize("restore", [False, True])
def test_process_exit_and_replay(library, phase, restore):
    import json
    import subprocess
    import sys

    with EchoMemoService(*library) as s:
        n = create(s)
        args = dict(action="trash", node_id="E26", expected_hash=n["content_hash"], reason="重复")
        if restore:
            moved = s.memory_manage(**args)
            args = dict(action="trash_restore", entry_id=moved["entry_id"], expected_hash=n["content_hash"])
        args["request_id"] = "interrupted"
    script = """
import json,os,sys
from echomemo.config import load_config
from echomemo.manage import MemoryManager
from echomemo.writer import Writer
w=Writer(load_config(sys.argv[1]),checkpoint=lambda phase,*_: os._exit(71) if phase==sys.argv[2] else None)
args=json.loads(sys.argv[3])
getattr(MemoryManager(w),args.pop('action'))(**args)
"""
    assert subprocess.run([sys.executable,"-c",script,str(library[0].path),phase,json.dumps(args)]).returncode == 71
    if not restore and phase == "prepared":
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(library[0].data_dir / "index.sqlite")) as db:
            manifest, = db.execute("SELECT manifest FROM mutation_log WHERE state='prepared'").fetchone()
        pending = json.loads(manifest)
        assert set(pending["files"][0]) == {"path", "old_hash"}
        assert (library[0].memory.memory_dir / pending["files"][0]["path"]).is_file()

    with EchoMemoService(*library) as s:
        replay = s.memory_manage(**args)
        assert replay["ok"] and s.memory_manage(**args)==replay
        assert bool(s.memory_manage("trash_list")["entries"]) != restore
        assert bool(s.memory_recall(queries=["铜铃路线"])["hits"]) == restore


@pytest.mark.parametrize("restore", [False, True])
def test_editor_save_after_disk_change_is_not_a_success_receipt(library, restore):
    with EchoMemoService(*library) as s:
        n = create(s)
        path = s.writer.root / n["rel_path"]
        original = path.read_bytes()
        args = dict(action="trash", node_id=n["id"], expected_hash=n["content_hash"], reason="核对")
        if restore:
            moved = s.memory_manage(**args)
            args = dict(action="trash_restore", entry_id=moved["entry_id"], expected_hash=n["content_hash"])

        def edit(phase, *_):
            if phase == "file_replaced":
                path.write_bytes(original + b"\nAnother editor.")

        s.writer.store.checkpoint = edit
        with pytest.raises(WriteError) as error:
            s.memory_manage(**args, request_id="changed-before-index")
        assert error.value.code == "conflict"
        assert error.value.details["applied"] == [n["rel_path"]]
        status = s.writer.transaction_status(error.value.tx_id)
        assert status["state"] == "conflict" and status["applied"] == [n["rel_path"]]
        assert s.writer.store.receipt("changed-before-index") is None
        assert path.read_bytes() == original + b"\nAnother editor."
        entry, = s.memory_manage("trash_list")["entries"]
        assert s.memory_manage("trash_read", entry_id=entry["entry_id"])["markdown"] == original.decode()


@pytest.mark.parametrize("restore", [False, True])
def test_request_with_recorded_conflict_cannot_be_applied_again(library, restore):
    with EchoMemoService(*library) as s:
        note = create(s)
        path = s.writer.root / note["rel_path"]
        original = path.read_bytes()
        args = dict(action="trash", node_id=note["id"], expected_hash=note["content_hash"], reason="重复")
        if restore:
            moved = s.memory_manage(**args)
            args = dict(action="trash_restore", entry_id=moved["entry_id"], expected_hash=note["content_hash"])

        def external_edit(phase, *_):
            if phase == "prepared":
                path.write_bytes(original + b"\nexternal edit\n")

        s.writer.store.checkpoint = external_edit
        with pytest.raises(WriteError) as first:
            s.memory_manage(**args, request_id="interrupted")
        assert first.value.code == "conflict"
        assert path.read_bytes() != original
        if restore:
            path.unlink()
        else:
            path.write_bytes(original)

    with EchoMemoService(*library) as s:
        with pytest.raises(WriteError) as replay:
            s.memory_manage(**args, request_id="interrupted")
        assert replay.value.code == "conflict"
        assert path.exists() != restore
        result = s.memory_manage(**args, request_id="reviewed-again")
        assert path.exists() == restore
        assert s.memory_manage(**args, request_id="reviewed-again") == result


def test_conflicts_copy_and_old_entry(library, tmp_path):
    from echomemo.copy_profile import copy_profile
    with EchoMemoService(*library) as s:
        n = create(s)
        args = dict(node_id="E26",reason="误建",expected_hash=n["content_hash"])
        with pytest.raises(WriteError):
            s.memory_manage("trash",**dict(args,expected_hash="stale"))
        moved = s.memory_manage("trash",**args)
        restore = dict(entry_id=moved["entry_id"], expected_hash=n["content_hash"])
        path = s.writer.root/n["rel_path"]
        path.write_text("later",encoding="utf8")
        with pytest.raises(WriteError):
            s.memory_manage("trash_restore",**restore)
        assert path.read_text()=="later"
        path.unlink()
    copied = copy_profile(library[0].path,tmp_path/"backup/dev/sample")
    with EchoMemoService(load_config(copied),library[1]) as s:
        s.memory_manage("trash_restore",**restore)
        second = s.memory_manage("trash",**args)
        assert second["entry_id"] != moved["entry_id"]
        with pytest.raises(WriteError):
            s.memory_manage("trash_restore",**restore)
    with EchoMemoService(*library) as s:
        assert s.memory_manage("trash_list")["entries"][0]["entry_id"]==moved["entry_id"]


def test_topic_order_boot_and_links(library):
    with EchoMemoService(*library) as s:
        parent = s.memory_write("create",folder="00_Topics",title="北馆",node_id="T",summary="取件",
                                keywords=["北馆"],content="北馆主题")
        old = s.memory_write("create",title="凭证",node_id="E17",topics=["T"],pinned="core",summary="周四",
                             keywords=["凭证"],content="周四带纸质凭证")
        new = s.memory_write("create",title="侧门",node_id="E21",updates=["E17"],summary="侧门",
                             keywords=["侧门"],content="从侧门领取")
        assert "周四带纸质凭证" in s.memory_boot()
        moved = s.memory_manage("trash",node_id="E17",expected_hash=old["content_hash"],reason="误判重复",successor="E21")
        assert ["E21","updates","E17"] in moved["relations"]
        assert "周四带纸质凭证" not in s.memory_boot()
        topic = s.memory_manage("trash",node_id="T",expected_hash=parent["content_hash"],reason="空主题")
        def restore(entry):
            return s.memory_manage("trash_restore",entry_id=entry["entry_id"],expected_hash=entry["content_hash"])
        with pytest.raises(WriteError,match="原主题"):
            restore(moved)
        restore(topic)
        restore(moved)
        assert "周四带纸质凭证" in s.memory_boot()
        assert s.memory_read("E21")["content_hash"]==new["content_hash"]
        assert s.memory_read("E21")["updates"][0]["id"]=="E17"


def test_merged_draft_restores_at_last_path_without_reverting_successor(library):
    with EchoMemoService(*library) as s:
        n = create(s)
        old = s.writer.root / n["rel_path"]
        moved_path = old.with_name("重新整理过的路线.md")
        old.rename(moved_path)
        raw = moved_path.read_bytes()
        successor = s.memory_write("create", node_id="E21", title="取件安排", summary="周四到侧门",
                                   keywords=["取件"], content="周四带纸质凭证，到侧门领取。")
        request = dict(action="trash", node_id=n["id"], expected_hash=n["content_hash"], successor="E21")
        context = dict(round_id="round-1", item_id="merge-1", reason="已并入取件安排", evidence=["E21"])
        with pytest.raises(WriteError) as missing_reason:
            s.invoke("memory_manage", request)
        assert missing_reason.value.code == "invalid_arguments"
        with pytest.raises(WriteError) as old_arguments:
            s.invoke("memory_manage", dict(request, reason="已并入取件安排", round_id="round-1", item_id="merge-1"))
        assert old_arguments.value.code == "invalid_arguments"
        item = s.invoke("memory_manage", dict(request, change=context, request_id="merge-move"))
        assert s.invoke("memory_manage", dict(request, change=context, request_id="merge-move")) == item
        with pytest.raises(WriteError) as receipt:
            s.invoke("memory_manage", dict(request, change=dict(context, item_id="other"), request_id="merge-move"))
        assert receipt.value.code == "conflict"
        recorded = history.detail(s.writer, item["tx_id"])[0]["info"]
        assert {key: recorded[key] for key in context} == context
        later = s.memory_write("patch", node_id="E21", expected_hash=successor["content_hash"],
                               old_text="侧门", new_text="东门")
        saved = s.memory_manage("trash_read", entry_id=item["entry_id"])
        assert (saved["successor"], saved["round_id"], saved["item_id"]) == ("E21", "round-1", "merge-1")
        assert saved["reason"] == context["reason"]
        s.memory_manage("trash_restore", entry_id=item["entry_id"], expected_hash=n["content_hash"])
        assert moved_path.read_bytes() == raw and not old.exists()
        assert s.memory_read("E21")["content_hash"] == later["content_hash"]


def test_long_original_and_corruption(library):
    from echomemo.recovery import trash_path

    with EchoMemoService(*library) as s:
        n = s.memory_write("create", title="长篇", keywords=["长篇"], summary="全文", content="旧记录" * 4300)
        moved = s.memory_manage("trash", node_id=n["id"], expected_hash=n["content_hash"], reason="重复")
        key = moved["entry_id"]
        first = s.memory_manage("trash_read", entry_id=key)
        last = s.memory_manage("trash_read", entry_id=key, offset=first["next_offset"])
        original = trash_path(s.writer.root, key)
        assert last["next_offset"] is None
        assert first["markdown"] + last["markdown"] == original.read_bytes().decode("utf-8-sig")
        original.write_bytes(b"damaged")
        with pytest.raises(WriteError, match="原件"):
            s.memory_manage("trash_restore", entry_id=key, expected_hash=n["content_hash"])
        assert not (s.writer.root / n["rel_path"]).exists()



def test_restore_resolves_both_directions_from_current_markdown(library):
    from echomemo.relations import RELATION_FIELDS

    with EchoMemoService(*library) as s:
        def add(key, body="记录", **fields):
            return s.memory_write("create", node_id=key, title=key, summary=key,
                                  keywords=[key], content=body, **fields)

        def move(note):
            return s.memory_manage("trash", node_id=note["id"], expected_hash=note["content_hash"], reason="核对关系")

        def restore(item):
            s.memory_manage("trash_restore", entry_id=item["entry_id"], expected_hash=item["content_hash"])

        def edges(key):
            doc = s.memory_read(key, record_usage=False)
            return {field: [link["id"] for link in doc[field] if link.get("exists", True)]
                    for pair in RELATION_FIELDS.values() for field in pair}

        first = add("T1", folder="00_Topics")
        second = add("T2", folder="00_Topics", succeeds_topic=["T1"])
        for topic in (first, second):
            restore(move(topic))
            assert edges("T1")["succeeded_by_topic"] == ["T2"]
            assert edges("T2")["succeeds_topic"] == ["T1"]

        def links(key):
            return {name: [key] for name in ("updates", "extends", "derives", "caused_by")}

        add("A")
        middle = add("B", "中间通知 [[A]]", topics=["T2"], **links("A"))
        latest = add("C", "新通知 [[B]]", **links("B"))
        before = {key: edges(key) for key in "ABC"}
        restore(move(middle))
        assert {key: edges(key) for key in "ABC"} == before
        assert s.memory_read("B")["topics"][0]["id"] == "T2"

        item = move(middle)
        s.memory_write("update", node_id="C", expected_hash=latest["content_hash"],
                       updates=[], content="后来移除正文引用和更新关系，保留原因。")
        restore(item)
        current = edges("B")
        assert not current["updated_by"] and not current["linked_from"]
        assert current["causes"] == ["C"]
