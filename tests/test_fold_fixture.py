from pathlib import Path
from hashlib import sha256
import json

import pytest


@pytest.fixture
def fold(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import fold_benchmark
    return fold_benchmark


def test_release_and_edges(fold, tmp_path):
    frozen = json.loads((fold.ROOT / "freeze.json").read_bytes())
    for name, digest in frozen.items():
        assert sha256((fold.ROOT / name).read_bytes()).hexdigest() == digest, name
    assert len(fold.questions()) == 48
    for phase, count in zip("ABC", (25, 34, 60)):
        entries, edges = fold.build(tmp_path / phase, phase, "full")
        ids = {e["target_id"] for e in entries}
        assert len(ids) == count
        assert ("L10" in ids) == (phase == "C")
        assert ("P02" in ids) == (phase != "A")
        assert ("P03" in ids) == (phase == "C")
    assert {kind for src, dst, kind in edges if (src,dst)==("S02","S01")} == {"updates","derives"}
    assert ("X05","X04","contradicts") in edges
    assert ("J07","J08","wikilink") in edges
    assert sum(i.startswith("T") for i in ids) == 10


def test_agentic_role(fold, tmp_path):
    from fold_role_check import check, pairs

    assert "株式" in pairs("㍿")

    out = tmp_path / "role-check"
    check(out)
    cards = json.loads((out / "separate.json").read_bytes())
    assert len(cards) == 71
    assert sum("when_to_read" in card for card in cards) == 8
    assert "when_to_read" not in (out / "original.json").read_text("utf8")
    assert "我怎样回忆和记录" in (out / "入口提醒.txt").read_text("utf8")


def test_combined_question_bank(fold):
    from fold_question_bank import bank, render

    rows = bank()
    assert sum(r["phase"] in "ABC" for r in rows) == 54
    assert sum(r["phase"] in "DV" for r in rows) == 14
    assert (fold.ROOT / "统一题库.md").read_text("utf8") == render(rows)


def test_fold_terminal_delivery_and_scope(fold, tmp_path):
    from echomemo.mcp_server import compact_recall

    raw_pages = {}
    for variant in ("full", "local-gap", "foreign"):
        stage = tmp_path / variant
        entries, _ = fold.build(stage, "C", variant)
        workspace = tmp_path / (variant + "-workspace")
        workspace.mkdir()
        writer = fold.isolated_writer(stage, workspace)
        fold.verify_index(writer, entries)
        with fold.EchoMemoService(writer.config, writer.modules) as service:
            def search(term, **opts):
                return service.memory_recall(queries=[term], scope="self", record_usage=False, **opts)

            raw_pages[variant] = search("紫帆" if variant == "foreign" else "铜铃", top_k=1)
            if variant != "full":
                continue

            def recall(term, **opts):
                return compact_recall(search(term, **opts))

            for term, hit, peer in (("馆务", "X04", "X05"), ("票桌", "X05", "X04")):
                single = recall(term, top_k=1)
                assert [row["node_id"] for row in single["hits"]] == [hit]
                assert "supplements" not in single
                read = service.memory_read(hit, record_usage=False)
                assert "contradicts" not in read
                assert peer not in {r["id"] for r in read.get("related", [])}
            page = compact_recall(raw_pages[variant])
            assert [h["node_id"] for h in page["hits"]] == ["P01"]
            assert page["hits"][0]["latest_ids"] == ["P03"]
            assert any(r["id"] == "P02" for r in page["hits"][0]["related"])
            assert page["supplements"][0]["id"] == "P03"
            assert page["supplements"][0]["date"] == "2023-04-09"
            assert "侧门" in page["supplements"][0]["summary"]
            assert service.memory_read("P01", record_usage=False)["supplements"] == page["supplements"]
            direct = recall("改期", top_k=1)
            assert [h["node_id"] for h in direct["hits"]] == ["P02"]
            assert direct["supplements"] == [
                dict(page["supplements"][0], links=[dict(via="P02", reason="latest_update")])
            ]
            assert "supplements" not in service.memory_read("P02", record_usage=False)
            assert "supplements" not in recall("铜铃", offset=1, top_k=1)
            assert "P01" not in str(recall("铜铃", folder="03_Journal"))
            assert "supplements" not in recall("花格窗", topics=["T01"])
    mixed = compact_recall(dict(raw_pages["local-gap"], shared=[raw_pages["foreign"]]))
    assert [(s["id"], s["date"]) for s in mixed["supplements"]] == [("P02", "2023-03-15")]
    assert "P03" not in str(mixed["hits"] + mixed["supplements"])
    assert mixed["shared"][0]["hits"][0]["node_id"] == "P03"


@pytest.mark.parametrize("variant,count", [
    ("cycle",60), ("missing",59), ("wide",124), ("local-gap",59), ("foreign",1),
    ("dream",60), ("write",59), ("cut",60),
])
def test_variants(fold, tmp_path, variant, count):
    stage = tmp_path / "stage"
    entries, edges = fold.build(stage, "C", variant)
    assert len(entries) == count
    writer = fold.isolated_writer(stage, tmp_path)
    fold.verify_index(writer, entries)
    if variant in {"cycle", "missing", "wide"}:
        with fold.EchoMemoService(writer.config, writer.modules) as service:
            result = service.memory_recall(queries=["铜铃"], record_usage=False)
            hit = next(h for h in result["hits"] if h["id"] == "P01")
            evolution = hit.get("evolution", {})
            if variant == "cycle":
                assert "cycle" in evolution["warnings"]
            if variant == "wide":
                assert "branching" in evolution["warnings"]
                assert len(result["supplements"]) == 65
                assert sum("summary" in s for s in result["supplements"]) == 8
                assert sum(s.get("summary_omitted", False) for s in result["supplements"]) == 57
            else:
                assert not evolution.get("latest_candidates")
                assert "supplements" not in result
    if variant == "dream":
        assert ("X02","T04","topics") in edges
        assert not any(src == "X03" and kind == "topics" for src, _, kind in edges)
    if variant == "cut":
        assert ("J04","P09","updates") in edges and ("J04","P10","updates") not in edges
        with fold.EchoMemoService(writer.config, writer.modules) as service:
            old = service.memory_read("J04", record_usage=False)
            service.memory_write("update", node_id="J04", expected_hash=old["content_hash"], updates=["P09","P10"])
            new = service.memory_read("J04", record_usage=False)
            assert new["body"] == old["body"]
            with service.writer.read_snapshot() as db:
                assert set(db.execute("SELECT dst_id FROM node_relations WHERE src_id='J04' AND rel_type='updates'")) == {("P09",),("P10",)}
            service.memory_write("create", node_id="short_note", folder="02_Notes", title="雨伞",
                                 summary="伞留门边。", keywords=["雨伞"], content="收班时把伞靠在门边。")
            note = service.memory_read("short_note", record_usage=False)
            assert note["date"] and note["importance"] == 3 and note["status"] == "active"
