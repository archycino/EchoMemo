from pathlib import Path

import pytest


@pytest.fixture
def paths(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import reading_paths
    return reading_paths


def test_direction_batches_decay_and_gap(paths):
    b = lambda t, ids: paths.Batch(t, "r", "s", "active", tuple(ids))
    events = [b(0, "A"), b(1800, "BBC"), b(1801, "D"), b(3602, "E")]
    one, hot = paths.learn(events, "r", set("ABCDE"), 1)
    three, _ = paths.learn(events, "r", set("ABCDE"), 3)
    assert hot["B"] == 1
    assert one == {"A": {"B": .4, "C": .4}, "B": {"D": .8}, "C": {"D": .8}}
    assert three["A"]["D"] == .4
    assert three["A"]["B"] == pytest.approx(.4 * .95 ** .5)
    assert "D" not in three
    more, _ = paths.learn([b(i, x) for i, x in enumerate("ABCDE")], "r", set("ABCDE"), 3)
    assert more["A"]["D"] == pytest.approx(.2)  # A no longer contributes at E
    assert "E" not in more["A"]


@pytest.mark.parametrize("origin", ["boot", "exposure", "dream", "evaluation", "guided", "unknown"])
def test_exclusions_break_chain(paths, origin):
    b = paths.Batch
    events = [b(1, "r", "s", "active", ("A",)), b(2, "r", "s", origin, ("B",)),
              b(3, "r", "s", "active", ("C",)), b(4, "r", "", "active", ("B",)),
              b(5, "r", "other", "active", ("A",)), b(6, "foreign", "other", "active", ("B",))]
    weights, hot = paths.learn(events, "r", set("ABC"), 3)
    assert not weights and hot == {"A": 2, "C": 1}


def test_rebuild_visibility_cut_dedup_and_holdout(paths):
    b = paths.Batch
    events = [b(t, "r", s, "active", (i,)) for t, (s, i) in
              enumerate(zip("aabb", "ABAC"))]
    def run(ids="ABC", links=(), cuts=()):
        return paths.replay(events, 2, "r", dict(zip(ids, ids)),
                            lambda key: {"id": key, "supplements": [{"id": i} for i in links]}, cuts)
    assert run()["rows"][0]["cards"]["three"]["id"] == "B"
    for result in (run("AC"), run(links="B"), run(cuts=[("A", "B")])):
        assert result["rows"][0]["cards"]["three"] is None
    assert run(links="C")["explicit_hits"] == 1
    with pytest.raises(ValueError, match="straddles"):
        paths.replay(events, 1, "r", {}, None)
    with pytest.raises(ValueError, match="unordered"):
        paths.replay(events[::-1], 2, "r", {}, None)


def test_disposable_role(paths):
    from eval_reading_paths import run
    result = run()
    assert result["opportunities"] == 8
    assert result["explicit_hits"] == 1
    assert result["rows"][1]["cards"]["three"]["id"] == "L06"
    assert result["rows"][1]["cards"]["previous"]["id"] != "L06"
    assert result["rows"][3]["cards"]["previous"] is None
    policies = result["policies"]
    assert len(policies["rows"]) == 8
    candidate = next(r for r in policies["online"] if
                     (r["depth"], r["minimum"], r["limit"]) == (3, 1, 1))
    assert (candidate["hits"], candidate["cards"], candidate["excluded_reads"]) == (4, 9, 1)
    check = result["separate_check"]
    assert check["hidden"] is None and check["cut"] is None
    assert "灰抽屉" in check["manually_checked_body"]


def test_interleaved_sessions_and_uncertain_boundaries(paths):
    b = paths.Batch
    events = [
        b(0, "r", "a", "active", ("A",)),
        b(1, "r", "b", "active", ("B",)),
        b(2, "r", "a", "active", ("C",)),
        b(3, "r", "b", "active", ()),  # no successful read
        b(4, "r", "b", "active", ("D",)),
        b(5, "r", None, "active", ("E",)),
        b(6, "r", "a", "active", ("F",)),
    ]
    weights, hot = paths.learn(events, "r", set("ABCDEF"), 3)
    assert weights == {"A": {"C": .8}}
    assert "E" not in hot


def test_observed_cards_break_offline_learning_even_after_timeout(paths):
    b = paths.Batch
    events = [b(0, "r", "s", "active", ("A",), shown=("B",)),
              b(2000, "r", "s", "active", ("C",)),
              b(2001, "r", "s", "active", ("B",)),
              b(2002, "r", "s", "active", ("D",)),
              b(2003, "r", "s", "active", ("E",)),
              b(2004, "r", "other", "active", ("B",))]
    weights, hot = paths.learn(events, "r", set("ABCDE"), 3)
    assert weights == {"D": {"E": .8}}
    assert hot["B"] == 1


def test_live_resume_excludes_recommendations_and_breaks_both_sides(paths):
    import json
    from reading_trial import PathTrial
    state = {}
    titles = dict(zip("ABCDE", "ABCDE"))
    def read(chat, ids, t=1, **kwargs):
        return PathTrial(state, minimum=2).complete(chat, t, [{"id": i} for i in ids], titles,
                                         origin="active", **kwargs)
    for chat in ("one", "one", "two"):
        assert not read(chat, "A")[1]
        read(chat, "B")
    kind, cards = read("three", "A")
    assert kind == "active" and cards == [{"id": "B", "title": "B"}]
    state = json.loads(json.dumps(state))
    assert not read("three", "A", 4000)[1]
    before = json.dumps(state["edges"], sort_keys=True)
    assert read("three", "BC", 4001) == ("guided", [])
    assert read("three", "B", 4002) == ("guided", [])
    read("three", "D", 4003)
    assert json.dumps(state["edges"], sort_keys=True) == before
    read("three", "E", 4004)
    assert state["edges"]["D"] == {"E": .8}
    assert read("four", "B")[0] == "active"


def test_only_delivered_cards_are_excluded(paths):
    from reading_trial import PathTrial
    state = {}
    trial = PathTrial(state, minimum=1)
    titles = dict(zip("ABC", "ABC"))
    def read(chat, key, **kw):
        return trial.complete(chat, 1, [{"id": key}], titles, origin="active", **kw)
    read("one", "A")
    trial.complete("one", 2, [{"id": "B"}, {"id": "C"}], titles, origin="active")
    assert read("two", "A")[1][0]["id"] == "B"
    assert read("two", "C")[0] == "active"
    assert read("three", "A", offer=False)[1] == []
    assert read("three", "B")[0] == "active"
    assert read(None, "A") == ("unknown", [])


def test_competing_active_reads_decay_old_edges_and_evaluation_is_frozen(paths):
    from copy import deepcopy
    from reading_trial import PathTrial
    state = {}
    trial = PathTrial(state)
    titles = dict(zip("ABC", "ABC"))
    for n in range(4):
        for key in ("A", "B" if n < 2 else "C"):
            trial.complete(str(n), n, [{"id": key}], titles, origin="active", offer=False)
    assert trial.edges["A"]["B"] == pytest.approx(1.56 * .95 ** 2)
    assert trial.edges["A"]["C"] == pytest.approx(1.56)
    frozen = deepcopy(trial.edges)
    for key in "ABC":
        trial.complete("test", 10, [{"id": key}], titles, origin="evaluation")
    assert trial.edges == frozen


def test_recall_card_is_deduplicated_but_still_learns(paths):
    from reading_trial import PathTrial
    trial = PathTrial({}, minimum=1)
    titles = dict(zip("ABC", "ABC"))
    def read(chat, key):
        return trial.complete(chat, 0, [{"id": key}], titles, origin="active")
    read("train", "A")
    read("train", "B")
    trial.observe("use", {"hits": [{"id": "B", "title": "B"}]})
    assert read("use", "A") == ("active", [])
    assert read("use", "B") == ("active", [])
    assert trial.edges["A"]["B"] == pytest.approx(1.56)
    assert read("other", "A")[1][0]["id"] == "B"


def test_duplicate_top_card_stays_empty_instead_of_promoting_a_weaker_one(paths):
    from reading_trial import PathTrial
    trial = PathTrial({}, minimum=1)
    titles = dict(zip("ABC", "ABC"))
    for chat, target in enumerate("CBB"):
        for key in ("A", target):
            trial.complete(str(chat), 1, [{"id": key}], titles, origin="active", offer=False)
    trial.observe("fresh", {"hits": [{"id": "B", "title": "B"}]})
    assert trial.complete("fresh", 2, [{"id": "A"}], titles, origin="active") == ("active", [])
    assert trial.complete("fresh", 3, [{"id": "C"}], titles, origin="active")[0] == "active"
