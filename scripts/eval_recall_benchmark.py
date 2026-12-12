"""Freeze, run, and score an offline memory benchmark without versioning its private inputs."""

import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import platform
import re
import tempfile
from unittest.mock import patch

from echomemo.markdown import parse_markdown
from echomemo.modules import ModuleRegistry
from echomemo.tokenizer import normalize_text


METRICS = {
    "top5_threshold": 0.90,
    "rank_cutoff": 5,
    "unique": "Exactly one acceptable node ID; report Top 3, Top 5 and MRR@5 over these cases.",
    "cross_drawer": "Every required evidence group must appear in the Top 5.",
    "version_error": "A listed wrong-role or older/newer node precedes all accepted nodes in the Top 5.",
    "empty_recall": "No retrieval candidates on a no-answer question; evaluated separately from host abstention.",
    "host_answer": "The host cites an acceptable node for every evidence group and states every required fact.",
    "host_abstention": "The host visibly abstains on an unanswerable question. Any asserted answer is an unsupported answer.",
}
_CREDENTIAL = re.compile(
    r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]{12,}|\b(?:gh[opusr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,})"
    r'|((?:api[_-]?key|api[_-]?token|access[_-]?token|password|secret)\s*["\']?\s*[:=]\s*["\']?)[\w.+/=-]{12,}'
)


def _sha(data):
    return sha256(data).hexdigest()


def _json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _write_new(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)


def _snapshot_metadata(stage):
    """Verify the frozen Markdown file bytes without searching or scoring any question."""
    from benchmark_support import CONFIG, MODULES, candidate_files, candidate_manifest

    manifest, entries = candidate_manifest(stage)
    registry = ModuleRegistry.load(MODULES)
    node_ids = set()
    for row, raw in candidate_files(stage, entries):
        relative = row["target_path"]
        doc = parse_markdown(raw, relative, registry)
        if doc.id in node_ids or doc.id != row["target_id"]:
            raise ValueError(f"Candidate ID differs or is duplicated: {relative}")
        node_ids.add(doc.id)
    provenance = {
        "manifest_sha256": _sha(manifest), "candidate_nodes": len(entries),
        "modules_sha256": _sha(MODULES.read_bytes()), "configuration_sha256": _sha(CONFIG.encode("utf-8")),
    }
    return provenance, node_ids, entries


def _validate(cases, node_ids):
    if len(cases) < 20 or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("Use at least 20 questions with distinct IDs")
    for case in cases:
        ids = {node for goal in case["gold"] for node in goal["ids"]}
        wrong = set(case.get("wrong_versions", ()))
        if ids & wrong or (ids | wrong) - node_ids:
            raise ValueError(f"Question {case['id']} cites missing or contradictory nodes")
        if not case["gold"] and not case.get("absence"):
            raise ValueError(f"Unanswerable question {case['id']} needs a frozen explanation")
        if any(not group["ids"] or not group["facts"] or any(not fact for fact in group["facts"])
               for group in case["gold"]):
            raise ValueError(f"Question {case['id']} needs acceptable evidence and required facts")
        if set(case["request"]) - {"queries", "context_hints", "active_files", "topics", "folder", "layer",
                                   "include_completed", "intent"}:
            raise ValueError(f"Unexpected recall request fields in question {case['id']}")


def freeze(stage, questions, output):
    raw = questions.read_bytes()
    source = json.loads(raw)
    instant = datetime.fromisoformat(source["now"])
    if source["format_version"] != 1 or instant.utcoffset() is None:
        raise ValueError("Use format version 1 and a fixed time with a timezone offset")
    provenance, nodes, _ = _snapshot_metadata(stage)
    _validate(source["cases"], nodes)
    frozen = {
        **source, "provenance": provenance, "metrics": METRICS, "questions_sha256": _sha(raw),
    }
    encoded = _json_bytes(frozen)
    _write_new(output, encoded)
    _write_new(output.with_suffix(".sha256"), (_sha(encoded) + "\n").encode("ascii"))
    return {"questions": len(source["cases"]), "freeze_sha256": _sha(encoded), **provenance}


def _load_frozen(path):
    raw = path.read_bytes()
    digest = _sha(raw)
    if path.with_suffix(".sha256").read_text(encoding="ascii").strip() != digest:
        raise ValueError("The frozen benchmark bytes have changed")
    document = json.loads(raw)
    if document["format_version"] != 1 or document["metrics"] != METRICS:
        raise ValueError("The frozen metrics differ from this evaluator")
    return document, digest


def _question_score(case, results):
    ranks = {node: index for index, node in enumerate(results, start=1)}
    gold = case["gold"]
    required = [min((ranks[node] for node in group["ids"] if node in ranks), default=None) for group in gold]
    wrong = [ranks[node] for node in case.get("wrong_versions", []) if node in ranks]
    first_right = min((rank for rank in required if rank is not None), default=float("inf"))
    return {
        "id": case["id"], "category": case["category"], "ranked_ids": list(results),
        "expected_ranks": required, "unique": len(gold) == 1 and len(gold[0]["ids"]) == 1,
        "no_answer": not gold, "version_check": bool(case.get("wrong_versions")),
        "wrong_version_first": bool(wrong) and min(wrong) < first_right,
    }


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _retrieval_scores(questions):
    unique = [row for row in questions if row["unique"]]
    multi = [row for row in questions if not row["no_answer"] and not row["unique"]]
    no_answer = [row for row in questions if row["no_answer"]]
    version = [row for row in questions if row["version_check"]]
    unique_ranks = [row["expected_ranks"][0] for row in unique]
    return {
        "unique_cases": len(unique), "unique_top3": _ratio(sum(rank in (1, 2, 3) for rank in unique_ranks), len(unique)),
        "unique_top5": _ratio(sum(rank is not None for rank in unique_ranks), len(unique)),
        "unique_mrr_at_5": _ratio(sum(1 / rank for rank in unique_ranks if rank is not None), len(unique)),
        "multi_cases": len(multi),
        "multi_all_groups_top5": _ratio(sum(all(row["expected_ranks"]) for row in multi), len(multi)),
        "version_cases": len(version),
        "version_error_rate": _ratio(sum(row["wrong_version_first"] for row in version), len(version)),
        "no_answer_cases": len(no_answer),
        "empty_recall": _ratio(sum(not row["ranked_ids"] for row in no_answer), len(no_answer)),
    }


def _redact(text, masks):
    for value in masks:
        text = re.sub(re.escape(value), "[姓名已隐去]", text, flags=re.IGNORECASE)
    return _CREDENTIAL.sub(lambda match: (match[1] or match[2] or "") + "[凭据已隐去]", text)


def run(stage, pack, report_path, host_path):
    from verify_m1 import isolated_writer, verify_index
    from echomemo.service import EchoMemoService

    frozen, digest = _load_frozen(pack)
    provenance, _, entries = _snapshot_metadata(stage)
    if provenance != frozen["provenance"]:
        raise ValueError("The candidate, tokenizer, configuration, or module bytes differ from the freeze")
    now = datetime.fromisoformat(frozen["now"])
    questions = []
    evidence = {}
    host_questions = []
    with tempfile.TemporaryDirectory(prefix="echomemo-m3-eval-") as directory:
        workspace = Path(directory)
        with patch.object(tempfile, "tempdir", str(workspace)):
            writer = isolated_writer(stage, workspace)
            verify_index(writer, entries)
            with EchoMemoService(writer.config, writer.modules, now=lambda: now) as service:
                for case in frozen["cases"]:
                    response = service._search(
                        **case["request"], top_k=METRICS["rank_cutoff"], record_usage=False,
                    )
                    hits = [hit["id"] for hit in response["hits"]]
                    questions.append(_question_score(case, hits))
                    references = []
                    for node_id in hits:
                        if node_id not in evidence:
                            node = service.memory_read(node_id, record_usage=False)
                            evidence[node_id] = {
                                "id": f"E{len(evidence) + 1:03d}", "date": node["date"],
                                "title": _redact(node["title"], frozen.get("mask_literals", [])),
                                "body": _redact(node["body"], frozen.get("mask_literals", [])),
                            }
                        references.append(evidence[node_id]["id"])
                    host_questions.append({"id": case["id"], "question": case["question"], "evidence_ids": references})

    metrics = _retrieval_scores(questions)
    report = {
        "freeze_sha256": digest, "provenance": provenance, "python": platform.python_version(),
        "metrics": metrics, "questions": questions,
        "evidence_nodes": {entry["id"]: node for node, entry in evidence.items()},
    }
    packet = {
        "host": frozen["host"], "prompt": frozen["host_prompt"], "questions": host_questions,
        "evidence": {entry["id"]: entry for entry in evidence.values()},
    }
    _write_new(report_path, _json_bytes(report))
    _write_new(host_path, _json_bytes(packet))
    return metrics


def _normalized(value):
    return "".join(normalize_text(value).replace("\\", "/").split())


def _host_score(case, answer, nodes, available):
    citations = set(answer["citations"])
    if not citations.issubset(available):
        raise ValueError(f"Question {case['id']} cites evidence outside its packet")
    if answer["outcome"] not in {"answer", "abstain"} or not answer["answer"].strip():
        raise ValueError(f"Question {case['id']} is missing a valid outcome and answer text")
    cited = {nodes[cite] for cite in citations}
    replied = answer["outcome"] == "answer"
    actual = _normalized(answer["answer"])
    supported = []
    for group in case["gold"]:
        facts = [any(_normalized(alias) in actual for alias in variants) for variants in group["facts"]]
        supported.append(bool(cited.intersection(group["ids"])) and all(facts))
    return {
        "id": case["id"], "answered": replied, "no_answer": not case["gold"],
        "correct_answer": replied and bool(supported) and all(supported),
        "correct_abstention": not replied and not case["gold"],
        "unsupported_answer": replied and (not supported or not all(supported)),
        "wrong_version_cited": replied and bool(cited.intersection(case.get("wrong_versions", ()))) and not all(supported),
        "supported_groups": supported,
    }


def score_host(pack, report, packet, replies, output):
    frozen, digest = _load_frozen(pack)
    ranking = json.loads(report.read_bytes())
    if ranking["freeze_sha256"] != digest:
        raise ValueError("The retrieval report belongs to another frozen benchmark")
    packet_data = json.loads(packet.read_bytes())
    questions = packet_data["questions"]
    if packet_data["host"] != frozen["host"] or packet_data["prompt"] != frozen["host_prompt"]:
        raise ValueError("The host or blind prompt differs from the freeze")
    if [(row["id"], row["question"]) for row in questions] != [
        (row["id"], row["question"]) for row in frozen["cases"]
    ]:
        raise ValueError("The blind packet questions differ from the freeze")
    evidence_nodes = ranking["evidence_nodes"]
    by_question = {row["id"]: row["ranked_ids"] for row in ranking["questions"]}
    if any([evidence_nodes.get(ref) for ref in row["evidence_ids"]] != by_question[row["id"]] for row in questions):
        raise ValueError("The blind packet evidence differs from the retrieval report")
    available = {row["id"]: set(row["evidence_ids"]) for row in questions}
    answers = json.loads(replies.read_bytes())["answers"]
    by_id = {item["id"]: item for item in answers}
    if len(answers) != len(by_id) or set(by_id) != {case["id"] for case in frozen["cases"]}:
        raise ValueError("Submit exactly one answer per frozen question")
    evaluated = [_host_score(case, by_id[case["id"]], evidence_nodes, available[case["id"]])
                 for case in frozen["cases"]]
    absent = [row for row in evaluated if row["no_answer"]]
    metrics = {
        "answerable_cases": len(evaluated) - len(absent), "no_answer_cases": len(absent),
        "correct_answers": sum(row["correct_answer"] for row in evaluated),
        "unsupported_answers": sum(row["unsupported_answer"] for row in evaluated),
        "correct_abstentions": sum(row["correct_abstention"] for row in absent),
        "unsupported_on_no_answer": sum(row["unsupported_answer"] for row in absent),
        "wrong_version_cited": sum(row["wrong_version_cited"] for row in evaluated),
    }
    _write_new(output, _json_bytes({
        "freeze_sha256": digest, "host": frozen["host"], "host_packet_sha256": _sha(packet.read_bytes()),
        "replies_sha256": _sha(replies.read_bytes()), "metrics": metrics, "questions": evaluated,
    }))
    return metrics


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    modes = cli.add_subparsers(dest="mode", required=True)
    commands = (
        ("freeze", freeze, ("stage", "questions", "output")),
        ("run", run, ("stage", "pack", "report_path", "host_path")),
        ("score-host", score_host, ("pack", "report", "packet", "replies", "output")),
    )
    for name, handler, fields in commands:
        mode = modes.add_parser(name)
        for field in fields:
            mode.add_argument(field, type=Path)
        mode.set_defaults(handler=handler, fields=fields)
    args = cli.parse_args()
    result = args.handler(*(getattr(args, field) for field in args.fields))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
