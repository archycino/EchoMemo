from contextlib import closing
from contextvars import Context
import os
from pathlib import Path
import sqlite3

import pytest

from echomemo import history as h
from echomemo.config import load_config
from echomemo.errors import WriteError
from echomemo.modules import ModuleRegistry
from echomemo.service import EchoMemoService


@pytest.fixture
def library(tmp_path, role_config_path):
    return load_config(role_config_path(tmp_path / "dev/sample")), ModuleRegistry.load(Path("modules.toml"))


def create(s, key="E17"):
    return s.memory_write("create", node_id=key, title=key+"领取", summary="周四", keywords=["凭证"],
                          content="周四领取。截图无效。")


def edit(s, n, text, item="a"):
    return s.invoke("memory_write", dict(mode="append", node_id=n["id"], expected_hash=n["content_hash"],
                    content=text, change=context(item)))


def context(item):
    return dict(round_id="r", item_id=item, reason="核对通知", evidence=["E17"])


def apply(w, tx, **kw):
    return h.undo(w, tx, token=h.undo(w, tx, **kw)["token"], **kw)


def test_originals_review_replay_and_rebuild(library):
    with EchoMemoService(*library) as s:
        n = create(s)
        path = s.writer.root/n["rel_path"]
        raw = path.read_bytes()
        a = edit(s,n,"侧门领取")
        mid = path.read_bytes()
        b = edit(s,a,"带纸质凭证","b")
        tx = b["tx_id"]
        s.writer.rebuild()
    with EchoMemoService(*library) as s:
        w = s.writer
        assert h.detail(w, tx)[0]["files"][0]["old"] == mid.decode()
        h.mark(w,tx,[tx],True)
        assert h.listing(w)[0]["reviewed"]
        assert h.undo(w,a["tx_id"])["blocked"]
        token = h.undo(w,tx)["token"]
        result = h.undo(w,tx,token=token,request_id="undo1")
        assert h.undo(w,tx,token=token,request_id="undo1")==result
        assert path.read_bytes()==mid
        apply(w,a["tx_id"])
        assert path.read_bytes()==raw
        assert "侧门领取" not in str(s.memory_read("E17"))
        assert len(h.listing(w))==5


def test_create_receipt_belongs_to_the_recorded_item(library):
    request = dict(mode="create", node_id="N", title="领取地点", summary="地点更新", keywords=["领取"],
                   content="从侧门领取。", request_id="create-notice", change=context("create"))
    with EchoMemoService(*library) as s:
        result = s.invoke("memory_write", request)

    with EchoMemoService(*library) as s:
        assert s.invoke("memory_write", request) == result
        with pytest.raises(WriteError) as receipt:
            s.invoke("memory_write", dict(request, change=context("other")))
        assert receipt.value.code == "conflict"
        rows = h.listing(s.writer)
        assert len(rows) == 1 and rows[0]["info"]["item_id"] == "create"


def test_partial_round_and_stale_preview(library):
    with EchoMemoService(*library) as s:
        w = s.writer
        a = edit(s,create(s),"侧门")
        b = edit(s,create(s,"E31"),"花期","b")
        tx = a["tx_id"]
        old = h.undo(w,tx,whole=True)
        path = w.root/a["rel_path"]
        raw = path.read_bytes()+b"later"
        path.write_bytes(raw)
        with pytest.raises(WriteError):
            h.undo(w,tx,whole=True,token=old["token"])
        result = apply(w,tx,whole=True)
        assert result["blocked"] and result["accepted"]==[b["tx_id"]]
        assert path.read_bytes()==raw


@pytest.mark.parametrize("phase",["prepared","file_replaced","published"])
def test_mixed_recovery(library, phase):
    with EchoMemoService(*library) as s:
        w = s.writer
        a,b = create(s),create(s,"E21")
        edit(s,b,"合并通知")
        tx = s.invoke("memory_manage",dict(action="trash",node_id=a["id"],expected_hash=a["content_hash"],
                      reason="合并",successor=b["id"],change=context("a")))["tx_id"]
        assert len(h.detail(w,tx))==2
        token = h.undo(w,tx)["token"]
        def interrupt(at,*_):
            if at==phase:
                raise KeyboardInterrupt
        w.store.checkpoint=interrupt
        with pytest.raises(KeyboardInterrupt):
            h.undo(w,tx,token=token,request_id="mixed")
        w.store.checkpoint=None
    with EchoMemoService(*library) as s:
        result=h.undo(s.writer,tx,token=token,request_id="mixed")
        assert len(result["accepted"])==2
        assert not s.memory_manage("trash_list")["entries"]
        for n in (a,b):
            assert s.memory_read(n["id"])["content_hash"]==n["content_hash"]
        apply(s.writer,result["tx_id"])
        assert s.memory_manage("trash_list")["entries"][0]["id"]=="E17"


def test_no_original_no_write_and_create_to_bin(library):
    with EchoMemoService(*library) as s:
        w=s.writer
        n=create(s)
        path=w.root/n["rel_path"]
        raw=path.read_bytes()
        with closing(w.store.connect()) as db:
            db.execute("CREATE TRIGGER fail BEFORE INSERT ON originals BEGIN SELECT RAISE(ABORT,'full'); END")
            with pytest.raises(sqlite3.Error):
                edit(s,n,"不可写")
            db.execute("DROP TRIGGER fail")
        assert path.read_bytes()==raw and len(h.listing(w))==1
        undo=apply(w,n["tx_id"])
        assert not path.exists()
        apply(w,undo["tx_id"])
        assert path.read_bytes()==raw

def test_real_exit_mid_undo_and_external_conflict(library):
    import subprocess
    import sys
    with EchoMemoService(*library) as s:
        a,b=create(s),create(s,"E22")
        edit(s,a,"新地点")
        tx=edit(s,b,"凭证")["tx_id"]
        plan=h.undo(s.writer,tx)
        later=s.writer.root/a["rel_path"]
    script = """
import os,sys
from echomemo.config import load_config
from echomemo.writer import Writer
from echomemo.history import undo
w=Writer(load_config(sys.argv[1]),checkpoint=lambda phase,*_:os._exit(71) if phase=='file_replaced' else None)
undo(w,sys.argv[2],token=sys.argv[3],request_id='exit')
"""
    assert subprocess.run([sys.executable,"-c",script,str(library[0].path),tx,plan["token"]]).returncode==71
    raw=later.read_bytes()+b"manual"
    later.write_bytes(raw)
    with EchoMemoService(*library) as s:
        assert later.read_bytes()==raw
        assert s.memory_read(b["id"])["content_hash"]==b["content_hash"]
        row=h.listing(s.writer)[0]
        assert row["state"]=="conflict"
        assert {f["applied"] for f in h.detail(s.writer,row["tx"])[0]["files"]}=={True,False}
        with pytest.raises(WriteError):
            h.undo(s.writer,tx,token=plan["token"],request_id="exit")


def test_intervening_edit_and_corrupt_original(library):
    with EchoMemoService(*library) as s:
        w=s.writer
        a=edit(s,create(s),"第一次")
        mid=s.memory_write("append",node_id=a["id"],expected_hash=a["content_hash"],content="中间手改")
        b=edit(s,mid,"第二次")
        assert h.undo(w,b["tx_id"],whole=True)["blocked"]
        with closing(w.store.connect()) as db:
            db.execute("UPDATE originals SET raw=? WHERE hash=?",(b"bad",mid["content_hash"]))
        assert "校验失败" in h.undo(w,b["tx_id"])["blocked"][0]["reason"]


def test_round_reverses_two_steps_and_restores_original_bytes(library):
    with EchoMemoService(*library) as s:
        w = s.writer
        n = create(s)
        path = w.root / n["rel_path"]
        raw = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        raw = raw.replace(b"---\r\n", b"---\r\nextra_local: keep\r\n", 1)
        path.write_bytes(raw)
        w.reconcile()
        n["content_hash"] = s.memory_read(n["id"])["content_hash"]
        a = edit(s, n, "侧门")
        b = edit(s, a, "纸质凭证", "b")
        result = apply(w, b["tx_id"], whole=True)
        assert result["accepted"] == [b["tx_id"], a["tx_id"]]
        assert path.read_bytes() == raw
        with closing(w.store.connect()) as db:
            assert db.execute("SELECT count(*) FROM originals").fetchone()[0] == 4


def test_same_bytes_after_manual_restore_are_a_later_decision(library):
    with EchoMemoService(*library) as s:
        n = create(s)
        entry = s.memory_manage("trash",node_id=n["id"],expected_hash=n["content_hash"],reason="重复")
        s.memory_manage("trash_restore",entry_id=entry["entry_id"],expected_hash=n["content_hash"])
        assert h.undo(s.writer,n["tx_id"])["blocked"]


def test_copy_has_history_but_rejects_source_confirmation(library,tmp_path):
    from echomemo.copy_profile import copy_profile
    with EchoMemoService(*library) as s:
        n = create(s)
        a = edit(s,n,"副本")
        tx = a["tx_id"]
        token = h.undo(s.writer,tx)["token"]
    copied = copy_profile(library[0].path,tmp_path/"backup/dev/sample")
    with EchoMemoService(load_config(copied),library[1]) as s:
        with pytest.raises(WriteError):
            h.undo(s.writer,tx,token=token)
        apply(s.writer,tx)
        assert s.memory_read(n["id"])["content_hash"] == n["content_hash"]
    with EchoMemoService(*library) as s:
        assert s.memory_read(n["id"])["content_hash"] == a["content_hash"]


def test_event_date_correction_and_review_version(library):
    with EchoMemoService(*library) as s:
        n=s.memory_write("create",node_id="E15",title="旧通知",summary="原日期",keywords=["通知"],
                         content="周四领取",date="2025-04-03")
        a=s.invoke("memory_write",dict(mode="update",node_id="E15",expected_hash=n["content_hash"],
                                      date="2025-05-01",change=context("a")))
        h.mark(s.writer,a["tx_id"],[a["tx_id"]],True)
        with pytest.raises(WriteError):
            s.memory_write("update",node_id="E15",expected_hash=a["content_hash"],updates=["E15"])
        b=edit(s,a,"日期待核对")
        with pytest.raises(WriteError):
            h.mark(s.writer,a["tx_id"],[a["tx_id"]],True)
        assert not h.listing(s.writer)[0]["reviewed"]
        apply(s.writer,b["tx_id"])
        assert s.memory_read("E15")["content_hash"]==n["content_hash"]


def test_interrupted_mixed_move_is_visible_even_if_another_file_conflicts(library):
    with EchoMemoService(*library) as s:
        w = s.writer
        first = edit(s,create(s),"侧门")
        second = s.invoke("memory_write",dict(mode="create",node_id="E32",title="补记",summary="补记",
                          keywords=["记录"],content="凭证",change=context("a")))
        path = w.root / first["rel_path"]
        def interrupt(at, _, path=None):
            if at == "file_replaced" and path == second["rel_path"]:
                raise KeyboardInterrupt
        w.store.checkpoint = interrupt
        with pytest.raises(KeyboardInterrupt):
            apply(w,second["tx_id"])
        w.store.checkpoint = None
        raw = path.read_bytes()+b"manual"
        path.write_bytes(raw)
    with EchoMemoService(*library) as s:
        assert path.read_bytes() == raw
        assert h.listing(s.writer)[0]["state"] == "conflict"
        assert s.memory_manage("trash_list")["entries"][0]["id"] == "E32"


def test_missing_original_blocks_pending_replay(library):
    from echomemo.recovery import RecoveryPending
    with EchoMemoService(*library) as s:
        w = s.writer
        n = create(s)
        path = w.root / n["rel_path"]
        raw = path.read_bytes()
        def interrupt(at,*_):
            if at == "prepared":
                raise KeyboardInterrupt
        w.store.checkpoint = interrupt
        with pytest.raises(KeyboardInterrupt):
            edit(s,n,"不能丢原文")
        w.store.checkpoint = None
        with closing(w.store.connect()) as db:
            db.execute("DELETE FROM originals WHERE hash=?", (n["content_hash"],))
            with w.store.lock(), pytest.raises(RecoveryPending):
                w.store.recover_locked()
            assert path.read_bytes()==raw
            db.execute("INSERT INTO originals VALUES (?,?)",(n["content_hash"],raw))
        w.reconcile()
        assert path.read_bytes()!=raw


@pytest.mark.parametrize("conflicted", ["T", "N"])
def test_round_can_undo_independent_edits_to_a_topic_and_related_members(library, conflicted):
    with EchoMemoService(*library) as s:
        topic = s.memory_write("create", folder="00_Topics", node_id="T", title="北馆", summary="通知",
                               keywords=["北馆"], content="主题")
        note = s.memory_write("create", node_id="N", title="凭证", summary="条件", keywords=["领取"],
                              content="周四", topics=["T"])
        extra = s.memory_write("create", node_id="M", title="补充通知", summary="时间", keywords=["领取"],
                               content="参考 [[凭证]]。", topics=["T"], extends=["N"])
        originals = {n["id"]: n for n in (topic, note, extra)}
        edits = {
            "T": s.invoke("memory_write", dict(mode="update", node_id="T", summary="地点",
                          expected_hash=topic["content_hash"], change=context("topic"))),
            "N": edit(s, note, "纸质凭证", "proof"),
            "M": edit(s, extra, "下午领取", "time"),
        }
        w = s.writer
        path = w.root / edits[conflicted]["rel_path"]
        manual = path.read_bytes() + b"manual"
        path.write_bytes(manual)
        result = apply(w, edits[conflicted]["tx_id"], whole=True)
        assert [b["ids"] for b in result["blocked"]] == [[edits[conflicted]["tx_id"]]]
        assert set(result["accepted"]) == {e["tx_id"] for node, e in edits.items() if node != conflicted}
        assert path.read_bytes() == manual
        for node in originals.keys() - {conflicted}:
            assert s.memory_read(node)["content_hash"] == originals[node]["content_hash"]


def test_round_keeps_different_files_in_the_same_item_together(library):
    with EchoMemoService(*library) as s:
        a = edit(s, create(s), "侧门")
        b = edit(s, create(s, "E31"), "带凭证")
        path = s.writer.root / b["rel_path"]
        path.write_bytes(path.read_bytes() + b"manual")
        plan = h.undo(s.writer, a["tx_id"], whole=True)
        assert not plan["accepted"]
        assert plan["blocked"][0]["ids"] == [b["tx_id"], a["tx_id"]]


def test_undo_title_change_keeps_a_surviving_wikilink_resolvable(library):
    with EchoMemoService(*library) as s:
        target = create(s)
        source = create(s, "E31")
        renamed = s.invoke("memory_write", dict(mode="update", node_id=target["id"], title="北馆领取说明",
                           expected_hash=target["content_hash"], change=context("title")))
        link = edit(s, source, "详见 [[北馆领取说明]]。", "link")
        tx = renamed["tx_id"]
        w = s.writer
        assert not h.undo(w, tx)["accepted"]
        plan = h.undo(w, tx, whole=True)
        assert set(plan["accepted"]) == {tx, link["tx_id"]}
        path = w.root / link["rel_path"]
        path.write_bytes(path.read_bytes() + b"manual")
        with pytest.raises(WriteError):
            h.undo(w, tx, whole=True, token=plan["token"])
        blocked = h.undo(w, tx, whole=True)
        assert not blocked["accepted"]
        assert any(b["ids"] == [tx] and "E31" in b["reason"] for b in blocked["blocked"])


@pytest.mark.parametrize("reference", ["E17领取", "E17"])
def test_reverting_a_title_checks_ambiguous_names_but_keeps_id_links(reference, library):
    with EchoMemoService(*library) as s:
        note = create(s)
        tx = s.memory_write("update", node_id="E17", title="新地点", expected_hash=note["content_hash"])["tx_id"]
        other = create(s, "E31")
        s.memory_write("update", node_id="E31", title="E17领取", expected_hash=other["content_hash"])
        s.memory_write("create", node_id="C", title="领取通知", summary="时间", keywords=["领取"],
                       content=f"见 [[{reference}]]。")
        plan = h.undo(s.writer, tx)
        if reference == "E17":
            assert plan["accepted"] == [tx]
        else:
            assert not plan["accepted"] and "C" in plan["blocked"][0]["reason"]


@pytest.fixture
def case_renamed_note(library):
    if os.name != "nt":
        pytest.skip("Windows 路径大小写别名")
    with EchoMemoService(*library) as s:
        w = s.writer
        note = create(s)
        first = edit(s, note, "侧门")
        path = w.root / note["rel_path"]
        alias = path.with_name(path.name.replace("E17", "e17"))
        if not alias.exists():
            pytest.skip("测试目录区分大小写")
        path.rename(path.with_suffix(".tmp")).rename(alias)
        yield s, note, first, alias.relative_to(w.root).as_posix()


def test_undo_uses_current_spelling_and_honours_later_writes_through_a_case_alias(case_renamed_note):
    s, note, changed, alias = case_renamed_note
    tx = changed["tx_id"]
    plan = h.undo(s.writer, tx)
    assert [f["path"] for f in plan["files"]] == [alias]
    entry = s.memory_manage("trash", node_id=note["id"], expected_hash=changed["content_hash"], reason="暂存")
    s.memory_manage("trash_restore", entry_id=entry["entry_id"], expected_hash=changed["content_hash"])
    later = h.undo(s.writer, tx)
    assert not later["accepted"] and "后续写入" in later["blocked"][0]["reason"]


def test_round_reverses_edits_on_both_sides_of_a_case_only_rename(case_renamed_note):
    s, note, first, alias = case_renamed_note
    s.writer.reconcile()
    second = edit(s, first, "带纸质凭证", "proof")
    result = apply(s.writer, first["tx_id"], whole=True)
    assert result["accepted"] == [second["tx_id"], first["tx_id"]]
    assert s.memory_read(note["id"])["content_hash"] == note["content_hash"]
    assert s.memory_read(note["id"])["rel_path"] == alias


def test_round_can_remove_its_own_topic_and_restore_the_mount(library):
    with EchoMemoService(*library) as s:
        w = s.writer
        n = create(s)
        s.invoke("memory_write", dict(mode="create", folder="00_Topics", node_id="T", title="北馆",
                 summary="通知", keywords=["领取"], content="主题", change=context("topic")))
        mounted = s.invoke("memory_write", dict(mode="update", node_id=n["id"], topics=["T"],
                           expected_hash=n["content_hash"], change=context("mount")))
        tx = mounted["tx_id"]
        assert h.undo(w, tx)["files"]
        result = apply(w, tx, whole=True)
        assert s.memory_read(n["id"])["content_hash"] == n["content_hash"]
        assert [e["id"] for e in s.memory_manage("trash_list")["entries"]] == ["T"]
        apply(w, result["tx_id"])
        assert s.memory_read(n["id"])["content_hash"] == mounted["content_hash"]
        assert not s.memory_manage("trash_list")["entries"]


@pytest.mark.parametrize("same_round", [False, True])
def test_round_keeps_topic_with_a_later_or_conflicted_member(library, same_round):
    with EchoMemoService(*library) as s:
        t = s.invoke("memory_write", dict(mode="create", folder="00_Topics", node_id="T", title="北馆",
                     summary="通知", keywords=["领取"], content="主题", change=context("topic")))
        member = s.memory_write("create", node_id="N", title="补记", summary="条件", keywords=["领取"],
                                content="周四", topics=["T"], change=context("member") if same_round else None)
        if same_round:
            path = s.writer.root / member["rel_path"]
            path.write_bytes(path.read_bytes() + b"manual")
        plan = h.undo(s.writer, t["tx_id"], whole=True)
        assert not plan["accepted"]
        assert any(b["ids"] == [t["tx_id"]] and "N" in b["reason"] for b in plan["blocked"])


def test_round_restores_parent_before_child_even_across_items(library):
    with EchoMemoService(*library) as s:
        t = s.memory_write("create", folder="00_Topics", node_id="T", title="北馆",
                           summary="通知", keywords=["领取"], content="主题")
        n = s.memory_write("create", node_id="N", title="补记", summary="条件", keywords=["领取"],
                           content="周四", topics=["T"])
        for item in (n, t):
            tx = s.invoke("memory_manage", dict(action="trash", node_id=item["id"], reason="移出",
                          expected_hash=item["content_hash"], change=context(item["id"])))["tx_id"]
        assert len(h.undo(s.writer, tx, whole=True)["accepted"]) == 2
        result = apply(s.writer, tx, whole=True)
        assert not s.memory_manage("trash_list")["entries"]
        apply(s.writer, result["tx_id"])
        assert {e["id"] for e in s.memory_manage("trash_list")["entries"]} == {"T", "N"}


def test_undo_keeps_trash_entry_when_its_original_topic_was_removed_externally(library):
    with EchoMemoService(*library) as s:
        t = s.memory_write("create", folder="00_Topics", node_id="T", title="北馆", summary="通知",
                           keywords=["领取"], content="主题")
        n = s.memory_write("create", node_id="N", title="补记", summary="条件", keywords=["领取"],
                           content="周四", topics=["T"])
        tx = s.memory_manage("trash", node_id=n["id"], reason="回收", expected_hash=n["content_hash"])["tx_id"]
        (s.writer.root / t["rel_path"]).unlink()
        plan = h.undo(s.writer, tx)
        assert not plan["accepted"] and "原主题 T" in plan["blocked"][0]["reason"]
        assert [e["id"] for e in s.memory_manage("trash_list")["entries"]] == [n["id"]]


@pytest.mark.parametrize("same_item", [True, False])
@pytest.mark.parametrize("kind", ["updates", "wikilink"])
def test_round_removes_a_created_target_and_its_reference(library, same_item, kind):
    with EchoMemoService(*library) as s:
        a = create(s)
        b = s.invoke("memory_write", dict(mode="create", node_id="B", title="北馆领取说明", summary="纸证",
                     keywords=["领取"], content="只认纸凭证。", change=context("create")))
        patch = dict(content="见 [[北馆领取说明]]。") if kind == "wikilink" else dict(updates=[b["id"]])
        linked = s.invoke("memory_write", dict(mode="update", node_id=a["id"], expected_hash=a["content_hash"],
                          change=context("create" if same_item else "link"), **patch))
        w = s.writer
        raw_linked = (w.root / a["rel_path"]).read_bytes()
        raw_target = (w.root / b["rel_path"]).read_bytes()
        if not same_item:
            single = h.undo(w, b["tx_id"])
            assert not single["accepted"] and a["id"] in single["blocked"][0]["reason"]
        plan = h.undo(w, b["tx_id"], whole=True)
        assert [f["id"] for f in plan["files"]] == [a["id"], b["id"]]
        result = h.undo(w, b["tx_id"], whole=True, token=plan["token"])
        assert s.memory_read(a["id"])["content_hash"] == a["content_hash"]
        assert [e["id"] for e in s.memory_manage("trash_list")["entries"]] == [b["id"]]
        reverse = h.undo(w, result["tx_id"])
        assert [f["id"] for f in reverse["files"]] == [b["id"], a["id"]]
        h.undo(w, result["tx_id"], token=reverse["token"])
        assert (w.root / a["rel_path"]).read_bytes() == raw_linked
        assert (w.root / b["rel_path"]).read_bytes() == raw_target
        assert s.memory_read(a["id"])["content_hash"] == linked["content_hash"]
        with w.read_snapshot() as db:
            assert db.execute("SELECT dst_id FROM node_relations WHERE src_id=? AND rel_type=?",
                              (a["id"], kind)).fetchone() == (b["id"],)


@pytest.mark.parametrize("created_in_round", [True, False])
def test_round_keeps_the_target_title_used_by_a_restored_article(library, created_in_round):
    with EchoMemoService(*library) as s:
        external = s.memory_write("create", node_id="C", title="外部说明", summary="条件", keywords=["领取"],
                                  content="详见 [[新名说明]]。")
        removed = s.invoke("memory_manage", dict(action="trash", node_id="C", reason="整理",
                           expected_hash=external["content_hash"], change=context("restore")))
        target = s.memory_write("create", node_id="B", title="原名说明", summary="通知", keywords=["领取"],
                                content="条件", change=context("remove") if created_in_round else None)
        tx = s.invoke("memory_write", dict(mode="update", node_id="B", title="新名说明",
                      expected_hash=target["content_hash"], change=context("remove")))["tx_id"]
        plan = h.undo(s.writer, tx, whole=True)
        assert plan["accepted"] == [removed["tx_id"]]
        assert "C" in plan["blocked"][0]["reason"]
        assert ("wikilink" if created_in_round else "新名说明") in plan["blocked"][0]["reason"]
        h.undo(s.writer, tx, whole=True, token=plan["token"])
        assert s.memory_read("C")["content_hash"] == external["content_hash"]
        assert s.memory_read("B")["title"] == "新名说明"


def test_round_removal_ignores_a_reference_from_a_blocked_restore(library):
    with EchoMemoService(*library) as s:
        d = create(s, "D")
        c = s.memory_write("create", node_id="C", title="来源", summary="通知", keywords=["领取"],
                           content="新旧两篇。", updates=["B", "D"])
        blocked = s.invoke("memory_manage", dict(action="trash", node_id="C", reason="整理",
                           expected_hash=c["content_hash"], change=context("restore")))
        s.memory_manage("trash", node_id="D", expected_hash=d["content_hash"], reason="另一个事项")
        target = s.invoke("memory_write", dict(mode="create", node_id="B", title="后续通知", summary="地点",
                          keywords=["领取"], content="新地点。", change=context("remove")))
        plan = h.undo(s.writer, target["tx_id"], whole=True)
        assert plan["accepted"] == [target["tx_id"]]
        assert plan["blocked"][0]["ids"] == [blocked["tx_id"]] and "D" in plan["blocked"][0]["reason"]


def test_round_retains_external_referrer_and_reverses_a_relation_cycle(library):
    with EchoMemoService(*library) as s:
        def make(node, target, item):
            return s.invoke("memory_write", dict(mode="create", node_id=node, title=node, summary="通知",
                            keywords=["领取"], content="记事。", extends=[target], change=context(item)))

        a = make("A", "B", "a")
        b = make("B", "A", "b")
        source = s.memory_write("create", node_id="C", title="旁证", summary="通知", keywords=["领取"],
                                content="凭证补记。", extends=["A"])
        plan = h.undo(s.writer, b["tx_id"], whole=True)
        assert not plan["accepted"] and "C" in plan["blocked"][0]["reason"]
        s.memory_manage("trash", node_id="C", reason="旁证收回", expected_hash=source["content_hash"])
        reversed_round = apply(s.writer, b["tx_id"], whole=True)
        assert set(reversed_round["accepted"]) == {a["tx_id"], b["tx_id"]}
        apply(s.writer, reversed_round["tx_id"])
        with s.writer.read_snapshot() as db:
            assert db.execute("SELECT src_id,dst_id FROM node_relations ORDER BY src_id").fetchall() == [("A", "B"), ("B", "A")]


def test_recording_is_scoped_and_restored_even_when_inner_write_fails():
    assert h.origin.get() is None
    with h.recording("outer", round_id="R", item_id="A", reason="checked"):
        outer = h.origin.get()
        assert Context().run(h.origin.get) is None
        with pytest.raises(ValueError, match="cancelled"):
            with h.recording("inner", round_id="S", item_id="B"):
                assert h.change_context() == {"round_id": "S", "item_id": "B"}
                raise ValueError("cancelled")
        assert h.origin.get() is outer
        assert h.change_context() == {"round_id": "R", "item_id": "A", "reason": "checked"}
    assert h.origin.get() is None
    assert h.change_context() == {}
