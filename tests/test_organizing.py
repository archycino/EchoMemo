"""Check what the next host can discover after a real round of edits."""
import pytest

from echomemo import history
from echomemo.config import load_config
from echomemo.errors import WriteError
from echomemo.mcp_server import compact_read
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService


@pytest.fixture
def service(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    with EchoMemoService(config, load_modules(config)) as lib:
        yield lib


def create(lib, key, **arguments):
    values = dict(mode="create", node_id=key, title=key, summary="出发前核对时间",
                  keywords=["班次"], content="北站的时刻表。")
    return lib.invoke("memory_write", values | arguments)


def test_metadata_is_opt_in_and_independent_of_filters_and_paging(service):
    create(service, "rail", folder="00_Topics", module_type="schedule", pinned="core", group="交通")
    create(service, "trip", topics=["rail", "virtual"], importance=5, date="2020-01-02")
    simple = service.memory_browse()["catalog"]
    assert len(simple) == 2 and all("updated" not in c for c in simple)
    first = service.memory_browse(include_meta=True, top_k=1)
    assert first["catalog"] == [simple[0]] and simple[0]["is_virtual"]
    assert first["next"]["include_meta"] is True
    topic, = service.memory_browse(**first["next"])["catalog"]
    assert topic["group"] == "交通" and topic["module_type"] == "schedule"
    assert topic["pinned"] == "core" and topic["importance"] == 3
    member, = service.memory_browse(include_meta=True, topics=["rail"])["catalog"]
    assert member["date"] == "2020-01-02" and member["updated"] == service.writer.today().isoformat()
    assert member["folder"] == "03_Journal" and member["importance"] == 5
    assert "module_type" not in member and "group" not in member


def test_latest_update_keeps_its_summary_even_when_it_is_also_a_parent(service):
    create(service, "original", topics=["rules"])
    create(service, "interim", updates=["original"])
    create(service, "rules", folder="00_Topics", summary="现行规则见北门", updates=["interim"])
    doc = compact_read(service.memory_read("original"))
    assert doc["topics"] == [dict(id="rules", title="rules", status="active")]
    latest, = doc["supplements"]
    assert latest["id"] == "rules" and latest["summary"] == "现行规则见北门"


def test_recent_rounds_distinguish_writes_from_reviews_and_undo(service):
    def digest(n):
        return service.invoke("memory_manage", dict(action="dream_digest", recent_rounds=n))

    def mark(round_id, item_id, reason):
        return dict(round_id=round_id, item_id=item_id, reason=reason)

    def edit(node, why):
        return service.invoke("memory_write", dict(mode="append", node_id=node["id"], content=why["reason"],
                                                  expected_hash=node["content_hash"], change=why))

    a, b, c = [create(service, k) for k in "ABC"]
    assert digest(1)["recent_rounds"] == []
    a = edit(a, mark("early", "clock", "初稿"))
    a = edit(a, mark("now", "clock", "发车时间"))
    b = edit(b, mark("now", "gate", "站台更正"))
    a = edit(a, mark("now", "clock", "补充周末时间"))
    c = edit(c, mark("early", "crowd", "补上跨窗口旧轮的改动"))
    c = service.memory_write("append", node_id="C", content="日常记录", expected_hash=c["content_hash"])
    reviewed = {n["id"]: n["content_hash"] for n in (a, b, c)}
    service.invoke("memory_manage", dict(action="dream_finish", processed=reviewed,
                                         guide_version=digest(1)["skill"]["version"]))
    first = digest(1)
    assert first["pending"] == []
    assert [r["round_id"] for r in first["recent_rounds"]] == ["early"]
    early, now = digest(3)["recent_rounds"]
    assert early["changed_count"] == 2 and now["changed_count"] == 2
    assert now["last_change_at"].endswith("Z")
    assert now["items"] == [
        dict(item_id="clock", last_reason="补充周末时间", node_ids=["A"], transactions=2, undone=0),
        dict(item_id="gate", last_reason="站台更正", node_ids=["B"], transactions=1, undone=0),
    ]

    def undo(tx):
        preview = history.undo(service.writer, tx)
        return history.undo(service.writer, tx, token=preview["token"])

    reversal = undo(b["tx_id"])
    assert [i["undone"] for i in digest(2)["recent_rounds"][1]["items"]] == [0, 1]
    undo(reversal["tx_id"])
    assert digest(2)["recent_rounds"] == [early, now]
    for bad in (0, 4, True):
        with pytest.raises(WriteError):
            digest(bad)


def test_audit_separates_unresolved_names_refs_and_self_relations(service):
    create(service, "target", title="灯号")
    create(service, "other", folder="02_Notes", title="灯号")
    create(service, "source", extends=["source"], derives=["source"], caused_by=["source"],
           note_refs=["站务/手册.md"],
           content="[[灯号]] [[target|确切编号]] [[漏写的站名]] 和外部的 [[站务/手册]]。\n"
                   "Obsidian：[[交班/客流]]\n示例 `[[忽略]]`。")
    issues = service.manager.inspect_library()["audit"]
    assert issues["self_relations"] == [dict(node_id="source", rel_type=k)
                                        for k in ("caused_by", "derives", "extends")]
    assert issues["unresolved_wikilinks"] == [
        dict(node_id="source", target="灯号", reason="ambiguous"),
        dict(node_id="source", target="漏写的站名", reason="missing"),
    ]
    assert service.manager.dream_digest()["audit"] == issues
    create(service, "later", title="漏写的站名")
    assert service.manager.audit()["unresolved_wikilinks"] == issues["unresolved_wikilinks"][:1]
    assert {w["id"] for w in service.memory_read("source")["wikilinks"]} == {"target", "later"}
