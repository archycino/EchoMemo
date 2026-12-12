from importlib.util import module_from_spec, spec_from_file_location
from importlib import import_module
from hashlib import sha256
import json
from pathlib import Path

import pytest


def _load_benchmark():
    path = Path(__file__).resolve().parents[1] / "scripts" / "eval_recall_benchmark.py"
    spec = spec_from_file_location("eval_recall_benchmark", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


benchmark = _load_benchmark()


def _case(identifier, groups, wrong=()):
    return {"id": identifier, "category": "synthetic", "gold": groups, "wrong_versions": wrong}


def _goal(node, phrase):
    return {"ids": [node], "facts": [[phrase]]}


def test_retrieval_metrics_keep_unique_multi_version_and_unanswerable_separate():
    cases = [
        benchmark._question_score(_case("A", [_goal("new", "new date")], ["old"]), ["old", "new"]),
        benchmark._question_score(_case("B", [_goal("missing", "missing")]), ["unrelated"]),
        benchmark._question_score(_case("C", [_goal("left", "alpha"), _goal("right", "beta")]), ["left"]),
        benchmark._question_score(_case("D", []), ["distractor"]),
    ]
    metrics = benchmark._retrieval_scores(cases)
    assert metrics["unique_cases"] == 2
    assert metrics["unique_top3"] == metrics["unique_top5"] == 0.5
    assert metrics["unique_mrr_at_5"] == 0.25
    assert metrics["multi_all_groups_top5"] == 0.0
    assert metrics["version_error_rate"] == 1.0
    assert metrics["empty_recall"] == 0.0


def test_host_abstention_is_scored_separately_and_citations_stay_in_scope():
    citations = {"E1": "right", "E2": "other"}
    case = _case("A", [_goal("right", "2026-02-01")])
    good = {"outcome": "answer", "answer": "2026-02-01", "citations": ["E1"]}
    assert benchmark._host_score(case, good, citations, {"E1"})["correct_answer"]
    with pytest.raises(ValueError, match="outside its packet"):
        benchmark._host_score(case, good, citations, {"E2"})
    absent = _case("B", [])
    abstain = {"outcome": "abstain", "answer": "No supporting evidence.", "citations": []}
    assert benchmark._host_score(absent, abstain, citations, {"E1"})["correct_abstention"]
    assert benchmark._host_score(absent, good, citations, {"E1"})["unsupported_answer"]


def test_frozen_metrics_reject_modified_gold(tmp_path):
    pack = tmp_path / "freeze.json"
    original = benchmark._json_bytes({"format_version": 1, "metrics": benchmark.METRICS, "cases": []})
    pack.write_bytes(original)
    pack.with_suffix(".sha256").write_text(benchmark._sha(original), encoding="ascii")
    assert benchmark._load_frozen(pack)[0]["cases"] == []
    pack.write_bytes(original + b" ")
    with pytest.raises(ValueError, match="have changed"):
        benchmark._load_frozen(pack)


def test_benchmark_materializes_only_verified_manifest_files(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    fixture = import_module("benchmark_support")
    stage = tmp_path / "stage"
    source = stage / "staged" / "02_Notes"
    source.mkdir(parents=True)
    body = b"Verified body.\n"
    (source / "valid.md").write_bytes(body)
    (source / "unexpected.md").write_bytes(b"Out of scope.\n")
    manifest = stage / "manifest.json"
    row = {"target_path": "02_Notes/valid.md", "file_sha256": sha256(body).hexdigest()}
    manifest.write_text(json.dumps({"entries": [row]}), encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    fixture.prepare_candidate(stage, workspace)
    assert (workspace / "Memory/02_Notes/valid.md").read_bytes() == body
    assert not (workspace / "Memory/02_Notes/unexpected.md").exists()
    with pytest.raises(ValueError, match="Unexpected path"):
        list(fixture.candidate_files(stage, [row, {**row, "target_path": "02_Notes/../outside.md"}]))
    (source / "valid.md").write_bytes(b"Changed body.\n")
    with pytest.raises(ValueError, match="differ from the manifest"):
        list(fixture.candidate_files(stage, [row]))
