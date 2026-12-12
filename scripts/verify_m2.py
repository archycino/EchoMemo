"""Verify recall, Boot and Dreaming on a disposable corpus."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter_ns
from unittest.mock import patch

from echomemo.briefing import Briefing
from echomemo.manage import MemoryManager
from echomemo.markdown import parse_markdown
from echomemo.scorer import Scorer

from benchmark_support import MODULES, candidate_manifest
from verify_m1 import isolated_writer, require, verify_index


def copied_document(writer, row):
    relative = row["target_path"]
    return parse_markdown((writer.root / relative).read_bytes(), relative, writer.modules)


def verify_recall(writer, rows):
    scorer = Scorer(writer.indexer)
    with writer.read_snapshot() as db:
        for row in rows:
            doc = copied_document(writer, row)
            result = scorer.recall(queries=[doc.title], top_k=5, connection=db)
            require(any(hit["id"] == doc.id for hit in result["hits"]), "Recall missed a sample in Top 5")
        result = scorer.recall(queries=["qzxjkvplsm001neverfound"], top_k=5, connection=db)
        require(not result["hits"], "Recall returned a hit for a no-evidence query")
    return {"exact_title_top5_hits": len(rows), "no_match_queries": 1}


def verify_boot(writer, entries, samples):
    core = [copied_document(writer, row) for row in entries if row["pinned"] == "core"]
    with closing(Briefing(writer)) as briefing:
        start = perf_counter_ns()
        cold = briefing.build()
        cold_ms = (perf_counter_ns() - start) / 1_000_000
        timings = []
        for _ in range(samples):
            start = perf_counter_ns()
            warm = briefing.build()
            timings.append((perf_counter_ns() - start) / 1_000_000)
            require(warm.cached and warm.text == cold.text and warm.layers == cold.layers,
                    "Warm Boot did not validate the same cache")

    require(cold.status == "ok" and not cold.cached, "Initial Boot did not construct a fresh cache")
    require(cold.text.startswith("<inner_memory>\n") and cold.text.endswith("\n</inner_memory>"),
            "Boot did not return a complete memory wrapper")
    emitted = core
    require(all(doc.body in cold.text for doc in emitted), "A rendered core document lost original text")

    ordered_ids = [node_id for node_id in writer.config.memory.core_order_ids if any(doc.id == node_id for doc in emitted)]
    offsets = [cold.text.index(f"[{node_id}]\n") for node_id in ordered_ids]
    require(offsets == sorted(offsets), "Boot core order differs from configuration")
    timings.sort()
    return {
        "pack_sha256": sha256(cold.text.encode("utf-8")).hexdigest(),
        "estimated_tokens": cold.estimated_tokens,
        "core_total": len(core),
        "core_full": len(emitted),
        "layers": cold.layers,
        "cold_render_ms": round(cold_ms, 3),
        "warm_samples": samples,
        "warm_p50_ms": round(median(timings), 3),
        "warm_p95_ms": round(timings[ceil(samples * 0.95) - 1], 3),
    }


_REOPEN_PROCESS = """
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
from echomemo.briefing import Briefing
from echomemo.config import load_config
from echomemo.modules import ModuleRegistry
from echomemo.writer import Writer

workspace, modules_file = map(Path, sys.argv[1:])
with patch.object(tempfile, 'tempdir', str(workspace)):
    writer = Writer(load_config(workspace / 'config.toml', use_environment=False),
                    modules=ModuleRegistry.load(modules_file))
    result = Briefing(writer).build()
    if result.cached or result.status != 'ok' or 'M2 external offline edit marker' not in result.text:
        raise SystemExit('Offline edit was not reflected after startup')
"""


def verify_offline_edit(writer, workspace, core):
    path = writer.root / core["target_path"]
    with path.open("ab") as stream:
        stream.write(b"\nM2 external offline edit marker\n")
    start = perf_counter_ns()
    subprocess.run(
        [sys.executable, "-c", _REOPEN_PROCESS, str(workspace), str(MODULES)], check=True,
    )
    return {"verified": True, "process_start_to_boot_ms": round((perf_counter_ns() - start) / 1_000_000, 3)}


def verify_dreaming(writer, topic_row, child_row):
    manager = MemoryManager(writer)
    topic = copied_document(writer, topic_row)
    child = copied_document(writer, child_row)

    def confirm(version):
        digest = manager.dream_digest()
        require(child.id in {row["id"] for row in digest["pending"]}, "Changed version missing")
        manager.dream_finish(processed={child.id: version}, guide_version=digest["skill"]["version"])
        require(child.id not in {row["id"] for row in manager.dream_digest()["pending"]}, "Still pending")

    confirm(child.content_hash)
    changed = writer.patch_metadata(child.id, {"summary": "M2 disposable child summary"}, expected_hash=child.content_hash)
    confirm(changed.content_hash)
    result = manager.topic_retag(node_ids=[child.id], remove_topics=[topic.id],
                                 expected_hashes={child.id: changed.content_hash})
    confirm(result["nodes"][child.id]["content_hash"])
    require(copied_document(writer, child_row).body_bytes == child.body_bytes, "Dreaming changed original child body bytes")
    return {"versions_confirmed": 3}


def run(stage, samples):
    manifest, entries = candidate_manifest(stage)
    core_topics = {row["target_id"]: row for row in entries if row["pinned"] == "core" and row["layer"] == "L_topic"}
    child = next(row for row in entries if any(topic in core_topics for topic in row["topics"]))
    core = core_topics[next(topic for topic in child["topics"] if topic in core_topics)]
    open_topic = next(row for row in entries if row["pinned"] is False and row["layer"] == "L_topic")
    journal = next(row for row in entries if row["target_path"].startswith("03_Journal/"))
    with tempfile.TemporaryDirectory(prefix="echomemo-m2-") as directory:
        workspace = Path(directory)
        with patch.object(tempfile, "tempdir", str(workspace)):
            writer = isolated_writer(stage, workspace)
            verify_index(writer, entries)
            boot = verify_boot(writer, entries, samples)
            recall = verify_recall(writer, [core, child, open_topic, journal])
            restart = verify_offline_edit(writer, workspace, core)
            dreaming = verify_dreaming(writer, core, child)

    return {
        "candidate_manifest_sha256": sha256(manifest).hexdigest(), "candidate_nodes": len(entries),
        "platform": platform.platform(), "processor": platform.processor(), "python": platform.python_version(),
        "boot": boot,
        "recall": recall, "offline_edit_restart": restart, "dreaming": dreaming,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("stage", type=Path, help="Corpus with staged/ and manifest.json")
    cli.add_argument("--samples", type=int, default=100, help="Number of warm Boot timings")
    args = cli.parse_args()
    if args.samples < 1:
        cli.error("--samples must be positive")
    print(json.dumps(run(args.stage, args.samples), ensure_ascii=False, indent=2))
