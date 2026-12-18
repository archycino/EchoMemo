from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep

import pytest

from echomemo.config import load_config
from echomemo.evolution import EvolutionGraph
from echomemo.indexer import Indexer, read_open_counts
from echomemo.modules import ModuleRegistry
from echomemo.scorer import Scorer, activity_date, topic_heat
from echomemo.read_snapshot import read_snapshot
from echomemo.vectors import VectorIndex


PROJECT = Path(__file__).resolve().parents[1]
MODULES = PROJECT / "modules.toml"
NOW = datetime(2026, 12, 4, 8, tzinfo=UTC)


@pytest.fixture
def index(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path, vault=True))
    return Indexer(config, ModuleRegistry.load(MODULES))


def _note(index, file, node, metadata="", body=""):
    path = index.root / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nid: {node}\n{metadata}\n---\n{body}\n", encoding="utf-8")
    return path


def _recall(index, queries=(), **kwargs):
    with index.snapshot() as connection:
        return Scorer(index).recall(queries=queries, connection=connection, now=NOW, **kwargs)


def _ids(result):
    return [item["id"] for item in result["hits"]]


def test_broad_mode_is_decided_for_each_nonempty_keyword_page(index):
    _note(index, "02_Notes/a.md", "pickup", "title: Pickup", "ticket")
    _note(index, "02_Notes/b.md", "request", "title: Request", "ticket")
    index.reconcile()
    queries = ["pickup", "ticket cancelled"]
    mixed = _recall(index, queries)
    assert _ids(mixed) == ["pickup", "request"]
    assert "match_mode" not in mixed
    first = _recall(index, queries, top_k=1, include_next_offset=True)
    second = _recall(index, queries, top_k=1, offset=first["next_offset"], include_next_offset=True)
    assert first["hits"] + second["hits"] == mixed["hits"]
    assert "match_mode" not in first
    assert second["match_mode"] == "broad" and second["next_offset"] is None
    assert "match_mode" not in _recall(index, queries, offset=2)
    assert "match_mode" not in _recall(index, ["ticket cancelled"], top_k=0)
    assert "match_mode" not in _recall(index, ["cancelled"])
    assert "match_mode" not in _recall(index, ["ticket"])

    # Context only changes scores. Even a strict hint cannot qualify the primary query.
    broad = _recall(index, ["ticket cancelled"], context_hints=["ticket"], explain=True)
    assert broad["match_mode"] == "broad"
    assert len(broad["hits"]) == 2
    for hit in broad["hits"]:
        assert hit["explanation"]["query"]["broad"]
        assert not hit["explanation"]["context"]["broad"]


def test_lower_scoring_strict_query_still_rules_out_broad_mode(index):
    _note(index, "02_Notes/a.md", "top", "title: Amber record", "staple")
    _note(index, "02_Notes/b.md", "other", body="staple")
    _note(index, "02_Notes/c.md", "third", body="staple")
    index.reconcile()
    result = _recall(index, ["amber absent", "staple"], top_k=1, explain=True)
    hit, = result["hits"]
    assert hit["id"] == "top" and hit["explanation"]["query"]["broad"]
    assert "match_mode" not in result


def test_non_fts_matches_also_rule_out_broad_mode(index):
    # Symbols and glossary entries match the exact index without matching FTS.
    _note(index, "02_Notes/a.md", "catalog", "title: 🌧\nkeywords: [☂]\nglossary_terms: [雾礁 Ａ７]", "花园 pigment")
    index.reconcile()
    for term in ("🌧", "☂", "雾礁 a7"):
        result = _recall(index, ["pigment missing", term], explain=True)
        hit, = result["hits"]
        assert hit["explanation"]["query"]["broad"]
        assert hit["explanation"]["parts"]["exact"] == 25
        assert "match_mode" not in result
    single = _recall(index, ["pigment missing", "园"])
    assert _ids(single) == ["catalog"] and "match_mode" not in single


def test_vector_results_never_report_keyword_fallback(index, tmp_path):
    _note(index, "02_Notes/a.md", "catalog", body="pigment")
    index.reconcile()
    vectors = VectorIndex(None, tmp_path / "vectors.json", client=lambda texts: [[1.0] for _ in texts])
    request = dict(queries=["pigment missing"], context_hints=[])
    assert _recall(index, **request)["match_mode"] == "broad"
    match = vectors.prepare({"catalog": [[1.0]]}, request)
    result = _recall(index, **request, content_match=match)
    assert _ids(result) == ["catalog"] and "match_mode" not in result


@pytest.mark.parametrize(("query", "original"), [
    ("zebra", "zebra"),
    ("echomemo", "EchoMemo"),
    ("echomemo", "ＥｃｈｏＭｅｍｏ"),
    ("strasse", "Straße"),
    ("café", "Cafe\u0301"),
])
def test_normalized_body_matches_deliver_original_nested_excerpt(index, query, original):
    line = "ß" * 120 + f" raw {original} evidence " + "𠀀" * 120
    path = index.root / "02_Notes" / "evidence.md"
    path.parent.mkdir(exist_ok=True)
    body = f"## Outer\r\nEarlier\r\n### Inner\r\n{line}\r\n## Later\r\nUnrelated"
    path.write_bytes(("---\r\nid: evidence\r\n---\r\n" + body).encode("utf-8"))
    index.reconcile()

    hit, = _recall(index, [query])["hits"]
    assert hit["id"] == "evidence"
    assert f"raw {original} evidence" in hit["snippet"]
    assert hit["snippet"] in line and len(hit["snippet"]) <= 104
    assert hit["section_idx"] == 1
    with index.snapshot() as db:
        section = read_snapshot(db, index.modules, hit["id"], hit["section_idx"], None)
        assert section["body"] == f"### Inner\r\n{line}\r\n"


def test_normalized_excerpt_without_heading_and_title_matches(index):
    _note(index, "02_Notes/body.md", "body", "title: Setup", "The Memento entry is here.")
    _note(index, "02_Notes/title.md", "title", "title: Memento", "No extra detail.")
    index.reconcile()
    hits = {item["id"]: item for item in _recall(index, ["memento"])["hits"]}
    assert "The Memento" in hits["body"]["snippet"] and "section_idx" not in hits["body"]
    assert "snippet" not in hits["title"] and "section_idx" not in hits["title"]


def test_exact_excerpt_preserves_surrounding_lines(index):
    _note(index, "02_Notes/short.md", "short", "title: Setup",
          "## Previous\nContext first.\n## Next\nzebra\nTake the blue ticket.")
    index.reconcile()
    hit, = _recall(index, ["zebra"])["hits"]
    assert hit["snippet"].splitlines()[-4:] == ["Context first.", "## Next", "zebra", "Take the blue ticket."]
    assert hit["section_idx"] == 1


def test_excerpt_uses_the_section_with_the_normalized_match(index):
    _note(index, "02_Notes/coffee.md", "coffee", "title: Location",
          "## Previous\ncafe\u0301 at the old address.\n## Pickup\nUse the cafe at the station.")
    index.reconcile()

    hit, = _recall(index, ["cafe"])["hits"]

    assert "Use the cafe at the station." in hit["snippet"]
    assert hit["section_idx"] == 1
    with index.snapshot() as db:
        section = read_snapshot(db, index.modules, hit["id"], hit["section_idx"], None)
    assert section["body"].splitlines() == ["## Pickup", "Use the cafe at the station."]


def test_single_han_finds_snapshot_title_and_extended_character_with_filters(index):
    _note(index, "00_Topics/snapshot.md", "snapshot", "title: Overview", "## 近期动态\n无关内容。")
    _note(index, "02_Notes/title.md", "title", "title: 花园", "无关内容。")
    _note(index, "02_Notes/extended.md", "extended", body="## Here\n𰻞 𠀀。")
    _note(index, "04_Work/hidden.md", "hidden", body="携带雨伞。")
    index.reconcile()
    with index.snapshot() as db:
        # Isolate the snapshot field from the source body and FTS segmentation.
        db.execute("UPDATE nodes SET snapshot=? WHERE node_id=?", ("雨伞", "snapshot"))
        hit, = Scorer(index).recall(queries=["伞"], connection=db, now=NOW, folder="00_Topics", explain=True)["hits"]
    assert hit["id"] == "snapshot"
    assert hit["explanation"]["query"]["fields"] == ["summary_snapshot_headings"]
    assert "snippet" not in hit
    assert _ids(_recall(index, ["园"], folder="02_Notes")) == ["title"]
    hit, = _recall(index, ["𰻞"], folder="02_Notes")["hits"]
    assert hit["id"] == "extended" and hit["section_idx"] == 0 and "𰻞" in hit["snippet"]
    assert not _recall(index, ["伞"], folder="02_Notes")["hits"]


def test_without_vault_only_absolute_file_hints_are_ignored(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    index = Indexer(config, ModuleRegistry.load(MODULES))
    _note(index, "02_Notes/color.md", "color", "note_refs: [Research/Palette]")
    _note(index, "02_Notes/weather.md", "weather", "title: Rainfall")
    index.reconcile()

    # Without a vault root even a matching path suffix cannot identify the note.
    absolute = str(tmp_path / "Research" / "Palette.md")
    assert not _ids(_recall(index, active_files=[absolute]))
    assert _ids(_recall(index, ["Rainfall"], active_files=[absolute])) == ["weather"]
    assert _ids(_recall(index, active_files=[absolute, "Research/Palette.md"])) == ["color"]


def test_filters_gate_context_and_apply_file_bridge_without_reading_external_notes(index):
    _note(index, "00_Topics/drawer.md", "topic", "title: Paint archive\ngroup: Projects")
    _note(index, "02_Notes/strict.md", "outside", "title: Pigment recipe", "pigment resin")
    _note(index, "04_Games/only.md", "inside", "title: Slate\ntopics: [topic]", "pigment")
    _note(index, "04_Games/bridge.md", "bridge", "note_refs: [Research/Palette]\ntopics: [topic]")
    _note(index, "04_Games/related.md", "unrelated", "status: archived", "pigment pigment")
    external = index.vault / "Research" / "Palette.md"
    external.parent.mkdir()
    external.write_text("uniqueexternaltext", encoding="utf-8")
    index.reconcile()

    assert not _ids(_recall(index, context_hints=["Pigment recipe", "Paint archive"]))
    assert not _ids(_recall(index, ["uniqueexternaltext"]))
    from_path = _recall(index, ["snowflake"], active_files=[str(external)], layer="L_detail")
    assert _ids(from_path) == ["bridge"]
    assert "match_mode" not in from_path
    assert from_path["topic_overviews"][0]["group"] == "Projects"
    assert from_path["hits"][0]["note_refs"] == ["Research/Palette.md"]
    filtered = _recall(index, ["pigment resin"], folder="04_games", include_completed=False)
    assert _ids(filtered) == ["inside"]
    assert filtered["match_mode"] == "broad"
    assert _ids(_recall(index, ["pigment resin"], topics=["topic"])) == ["inside"]
    without_context = filtered["hits"][0]["score"]
    with_context = _recall(index, ["pigment resin"], folder="04_Games", topics=["topic"],
                           context_hints=["Paint archive"])["hits"][0]["score"]
    assert with_context > without_context


def test_update_intents_use_transitive_order_and_keep_cycles_and_branches_visible(index):
    _note(index, "02_Notes/old.md", "old", "importance: 5\nkeywords: [chronology]\nsummary: Original version\n"
          "date: 2025-01-01")
    _note(index, "02_Notes/mid.md", "middle", "updates: [old]\ndate: 2025-02-01")
    _note(index, "02_Notes/new.md", "new", "importance: 1\nkeywords: [chronology]\nupdates: [middle]\ndate: 2025-03-01")
    _note(index, "02_Notes/fork.md", "fork", "importance: 2\nkeywords: [chronology]\nupdates: [old]\ndate: 2025-04-01")
    _note(index, "02_Notes/independent.md", "independent", "extends: [old]\nderives: [old]\nkeywords: [chronology]\nimportance: 3")
    _note(index, "02_Notes/cycle_a.md", "cycle_a", "updates: [cycle_b]\nkeywords: [chronology]\nimportance: 3")
    _note(index, "02_Notes/cycle_b.md", "cycle_b", "updates: [cycle_a]\nkeywords: [chronology]\nimportance: 3")
    index.reconcile()

    history = _recall(index, ["chronology"], intent="history")
    automatic = _recall(index, ["chronology"], intent="auto")
    current = _recall(index, ["chronology"], intent="current")
    assert _ids(history)[0] == "old"
    order = _ids(current)
    assert order.index("old") > max(order.index("new"), order.index("fork"))
    assert _ids(_recall(index, ["chronology"], intent="current", top_k=2, offset=1)) == order[1:3]
    previous = next(item for item in history["hits"] if item["id"] == "old")
    reduced = next(item for item in automatic["hits"] if item["id"] == "old")
    assert reduced["score"] == pytest.approx(previous["score"] * 0.82, abs=0.01)
    assert previous["summary"] == reduced["summary"] == "Original version"
    assert [item["id"] for item in previous["superseded_by"]] == ["fork", "middle"]
    assert [item["id"] for item in previous["evolution"]["latest_candidates"]] == ["fork", "new"]
    assert "branching" in previous["evolution"]["warnings"]
    for node in ("cycle_a", "cycle_b", "independent"):
        old_score = next(item["score"] for item in history["hits"] if item["id"] == node)
        assert next(item["score"] for item in automatic["hits"] if item["id"] == node) == old_score
    with index.snapshot() as db:
        assert EvolutionGraph.from_index(db).cycles == (("cycle_a", "cycle_b"),)
        assert db.execute("SELECT src_id, dst_id FROM node_relations WHERE rel_type='derives'").fetchall() == [
            ("independent", "old"),
        ]


def test_recency_open_counts_and_parent_module_heat(index):
    _note(index, "00_Topics/strong.md", "strong", "module_type: project\nimportance: 5\nupdated: 2026-10-05")
    _note(index, "00_Topics/schedule.md", "schedule", "module_type: schedule\nimportance: 1\n"
          "date: 2027-06-01\nupdated: 2026-10-05")
    common = "keywords: [palette]\nimportance: 3\ndate: 2026-12-04"
    _note(index, "04_Work/active.md", "active", common + "\ntopics: [strong]")
    _note(index, "04_Work/secondary.md", "secondary", common + "\ntopics: [schedule]")
    _note(index, "04_Work/core.md", "core", common + "\ntopics: [strong]\npinned: core")
    _note(index, "04_Work/future.md", "future", "date: 2027-10-01\nupdated: 2026-10-05\ntopics: [schedule]")
    index.reconcile()

    baseline = _recall(index, ["palette"], layer="L_detail")
    assert _ids(baseline)[0] == "active"
    assert next(hit["score"] for hit in baseline["hits"] if hit["id"] == "active") > next(
        hit["score"] for hit in baseline["hits"] if hit["id"] == "core"
    )
    assert index.record_usage(["active"], "recall_impression", now=NOW) == 1
    assert _recall(index, ["palette"], layer="L_detail") == baseline

    with index.snapshot() as db:
        previous_heat = topic_heat(db, index.modules, now=NOW, timezone=index.config.memory.timezone)
    assert index.record_usage(["active"], "read_open", now=NOW) == 1
    assert index.record_usage(["active"], "read_open", now=NOW + timedelta(minutes=20)) == 0
    assert index.record_usage(["active"], "read_open", now=NOW + timedelta(hours=1)) == 1
    assert _recall(index, ["palette"], layer="L_detail")["hits"][0]["score"] > baseline["hits"][0]["score"]
    with index.snapshot() as db:
        heat = topic_heat(db, index.modules, now=NOW, timezone=index.config.memory.timezone)
        assert read_open_counts(db, NOW) == {"active": 1}
        assert heat["strong"] > previous_heat["strong"]
        assert heat["schedule"] == previous_heat["schedule"]
        assert activity_date("2027-06-01", "2026-10-05", 0, today=NOW.date(),
                             timezone=index.config.memory.timezone).isoformat() == "2026-10-05"
    expired = NOW + timedelta(days=90, hours=1)
    assert index.record_usage(["active"], "read_open", now=expired) == 1


def test_activity_date_precedence_and_local_fallback(index):
    def day(event, updated, modified=NOW):
        mtime_ns = int(modified.timestamp()) * 1_000_000_000
        return activity_date(event, updated, mtime_ns, today=NOW.date(), timezone=index.config.memory.timezone)

    assert day("2026-10-05", "2026-12-04").isoformat() == "2026-10-05"
    assert day("", "2026-10-05").isoformat() == "2026-10-05"
    assert day("", "", datetime(2026, 12, 1, 18, tzinfo=UTC)).isoformat() == "2026-12-02"
    assert day("2027-06-01", "2027-01-01", NOW + timedelta(days=1)) == NOW.date()


def test_maintenance_date_does_not_raise_recall_or_topic_heat(index):
    _note(index, "00_Topics/trip.md", "trip", "date: 2026-09-01")

    def scores(updated):
        _note(index, "03_Journal/visit.md", "visit",
              f"date: 2026-10-05\nupdated: {updated}\ntopics: [trip]\nkeywords: [ticket]")
        index.reconcile(force_hash=True)
        hit, = _recall(index, ["ticket"], explain=True)["hits"]
        with index.snapshot() as db:
            heat = topic_heat(db, index.modules, now=NOW, timezone=index.config.memory.timezone)
        return hit["explanation"]["factors"]["recency"], hit["score"], heat["trip"]

    assert scores("2026-10-05") == scores("2026-12-04")


def test_recall_prefers_longest_active_parent_half_life(index):
    config_path = index.config.path
    with config_path.open("a", encoding="utf-8") as settings:
        settings.write('\n[folders."04_Test"]\nhalf_life_days = 10\nrecency_amplitude = 0.85\n')
    index = Indexer(load_config(config_path), index.modules)
    _note(index, "00_Topics/project.md", "project", "module_type: project")
    _note(index, "00_Topics/domain.md", "domain", "module_type: domain")
    _note(index, "00_Topics/paused.md", "paused", "module_type: persona\nstatus: paused")
    common = "title: Pigment inventory\ndate: 2026-10-05"
    _note(index, "04_Test/folder.md", "folder", common)
    _note(index, "04_Test/parents.md", "parents", common + "\ntopics: [domain, project, paused]")
    _note(index, "04_Test/core.md", "core", common + "\npinned: core")
    index.reconcile()

    query = ["Pigment inventory"]
    baseline = {hit["id"]: hit["score"] for hit in _recall(index, query)["hits"]}
    assert baseline["folder"] == pytest.approx(baseline["core"] * (1 + 0.85 * 2 ** (-60 / 10)), abs=0.02)
    assert baseline["parents"] == pytest.approx(baseline["core"] * (1 + 0.85 * 2 ** (-60 / 90)), abs=0.02)


def test_index_update_preserves_old_view_across_processes(index, tmp_path):
    topic = _note(index, "00_Topics/drawer.md", "topic", "title: 星轨花园")
    original = index.reconcile().index_revision
    ready = tmp_path / "ready"
    go = tmp_path / "go"
    worker = """
from datetime import datetime
import json
from pathlib import Path
import sys
from time import monotonic, sleep
from echomemo.config import load_config
from echomemo.indexer import Indexer
from echomemo.modules import ModuleRegistry

config, modules, ready, go = sys.argv[1:]
index = Indexer(load_config(config), ModuleRegistry.load(modules))
with index.snapshot() as old:
    old_version = index.revisions(connection=old)[0]
    assert index.search('星轨花园', connection=old)
    Path(ready).touch()
    deadline = monotonic() + 25
    while not Path(go).exists():
        if monotonic() >= deadline:
            raise TimeoutError('No index update')
        sleep(0.02)
    assert index.revisions(connection=old)[0] == old_version
    assert index.search('星轨花园', connection=old)
    assert index.search('月海花园')
    new_version = index.revisions()[0]
    assert index.search('星轨花园', connection=old)
    count = index.record_usage(['topic'], 'read_open', now=datetime.fromisoformat('2026-12-04T16:10:00+08:00'))
print(json.dumps([old_version, new_version, count]))
"""
    command = [sys.executable, "-c", worker, str(index.config.path), str(MODULES), str(ready), str(go)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8") as process:
        try:
            deadline = monotonic() + 25
            while not ready.exists() and process.poll() is None and monotonic() < deadline:
                sleep(0.02)
            assert ready.exists()
            topic.write_bytes(topic.read_bytes().replace("星轨花园".encode(), "月海花园".encode()))
            changed = index.reconcile([topic], force_hash=True).index_revision
            assert changed != original
            go.touch()
            parent_count = index.record_usage(["topic"], "read_open", now=NOW)
            output, error = process.communicate(timeout=40)
            assert process.returncode == 0, error
            old_version, new_version, child_count = json.loads(output)
            assert (old_version, new_version) == (original, changed)
            assert parent_count + child_count == 1
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()


@pytest.mark.parametrize("intent", ["auto", "current", "history"])
def test_explanation_tracks_real_scores_fields_filters_and_order(index, intent):
    from math import prod

    _note(index, "02_Notes/a.md", "old", "title: Ochre\nkeywords: [Ochre]\nimportance: 5", "Ochre")
    _note(index, "02_Notes/b.md", "new", "title: Revised\nupdates: [old]", "Ochre")
    _note(index, "02_Notes/c.md", "closed", "status: archived", "Ochre")
    index.reconcile()
    args = dict(queries=["Ochre"], intent=intent, include_completed=False)
    plain = _recall(index, **args)
    traced = _recall(index, explain=True, **args)
    assert traced.pop("ranking") == dict(total=3, eligible=2, matched=2, intent=intent, offset=0, limit=8)
    reasons = {hit["id"]: hit.pop("explanation") for hit in traced["hits"]}
    assert traced == plain
    old = reasons["old"]
    assert {"title", "keywords", "body"} <= set(old["query"]["fields"])
    assert old["parts"]["exact"] == 25
    assert old["factors"]["evolution"] == (0.82 if intent == "auto" else 1)
    if intent == "current":
        assert (old["score_rank"], old["rank"], old["successors"]) == (1, 2, ["new"])
    for hit in traced["hits"]:
        reason = reasons[hit["id"]]
        assert round(sum(reason["parts"].values()) * prod(reason["factors"].values()), 2) == hit["score"]
    page = _recall(index, explain=True, offset=1, top_k=1, **args)
    assert page["hits"][0]["explanation"]["rank"] == 2
    assert _recall(index, explain=True, top_k=0, **args)["ranking"]["matched"] == 2
    broad = _recall(index, queries=["ochre nonexistent"], explain=True)
    assert broad["hits"][0]["explanation"]["query"]["broad"]
