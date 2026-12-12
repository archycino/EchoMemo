"""Measure local storage and indexing on disposable original and expanded candidate copies."""

import argparse
from datetime import datetime
from math import ceil
from pathlib import Path
import json
import platform
from statistics import median
import tempfile
from threading import Event
from time import monotonic, perf_counter_ns, sleep
from unittest.mock import patch

from echomemo.markdown import parse_markdown, patch_frontmatter
from echomemo.relations import WRITTEN_RELATIONS
from echomemo.service import EchoMemoService
from echomemo.watcher import MemoryWatcher

from eval_recall_benchmark import _json_bytes, _load_frozen, _snapshot_metadata, _write_new
from verify_m1 import isolated_writer, require


def _timer(call):
    started = perf_counter_ns()
    result = call()
    return (perf_counter_ns() - started) / 1_000_000, result


def _stats(values):
    values = sorted(values)
    return {
        "samples": len(values), "p50_ms": round(median(values), 3),
        "p95_ms": round(values[ceil(len(values) * 0.95) - 1], 3),
    }


def _remap(doc, ids):
    attributes = {"id": ids[doc.id]}
    for field in ("topics", *sorted(WRITTEN_RELATIONS)):
        if values := getattr(doc, field):
            attributes[field] = [ids.get(node_id, node_id) for node_id in values]
    return attributes


def _expand(writer, entries, copies):
    documents = []
    for item in entries:
        source = writer.root / item["target_path"]
        raw = source.read_bytes()
        doc = parse_markdown(raw, item["target_path"], writer.modules)
        documents.append((source.relative_to(writer.root), raw, doc))
    for replica in range(1, copies):
        ids = {doc.id: f"bench{replica:03d}_{doc.id}" for _, _, doc in documents}
        for relative, raw, doc in documents:
            if doc.layer == "L_topic":
                target = writer.root / relative.parts[0] / f"replica-{replica:03d}-{relative.name}"
            else:
                target = writer.root / relative.parts[0] / f"replica-{replica:03d}" / Path(*relative.parts[1:])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(patch_frontmatter(raw, _remap(doc, ids)))


def _observe_delay(service, relative, sample_count):
    file = service.writer.root / relative
    ready = Event()

    def on_change(paths):
        service.writer.reconcile(paths)
        ready.set()

    watcher = MemoryWatcher(service.writer.root, on_change)
    watcher.start()
    timings = []
    try:
        require(ready.wait(10), "The watcher did not finish its initial scan")
        for sample in range(sample_count):
            marker = f"bench external observation {sample}"
            with file.open("ab") as stream:
                stream.write(("\n" + marker + "\n").encode())
            start = perf_counter_ns()
            deadline = monotonic() + 10
            while True:
                with service.indexer.snapshot() as reader:
                    body = reader.execute("SELECT body_markdown FROM nodes WHERE rel_path=?", (relative,)).fetchone()[0]
                if marker in body:
                    timings.append((perf_counter_ns() - start) / 1_000_000)
                    break
                require(monotonic() < deadline, "The watcher did not publish an external edit")
                sleep(0.005)
    finally:
        watcher.stop()
    return _stats(timings)


class _Interrupted(BaseException):
    pass


def _recover_batch(service, nodes, sample):
    hashes = {node: service.memory_read(node, record_usage=False)["content_hash"] for node in nodes}
    patch_fields = {node: {"summary": f"benchmark recovered summary {sample}"} for node in nodes}

    def interrupt(phase, tx_id, path):
        if phase == "file_replaced":
            raise _Interrupted

    # The durable journal has been written, and one file has been replaced at this checkpoint.
    with patch.object(service.writer.store, "checkpoint", interrupt):
        try:
            service.writer.batch_patch_frontmatter(patch_fields, expected_hashes=hashes)
        except _Interrupted:
            pass
        else:
            raise RuntimeError("The benchmark did not interrupt the batch")

    def recovered_read():
        with service.writer.read_snapshot() as reader:
            return reader.execute("SELECT count(*) FROM mutation_log WHERE state='prepared'").fetchone()[0]

    elapsed, pending = _timer(recovered_read)
    require(pending == 0, "The benchmark failed to publish the recovered batch")
    return elapsed


def _mutations(service, entries, count):
    details = [row for row in entries if row["layer"] == "L_detail"]
    node_ids = [row["target_id"] for row in details[:3]]
    first = service.memory_read(node_ids[0], record_usage=False)
    similar, keywords, recoveries = [], [], []
    for sample in range(count):
        elapsed, response = _timer(lambda: service.memory_write(
            summary="记录摘要", keywords=["记录词"], mode="create", folder="04_Benchmark", title=first["title"], content="Disposable performance note.",
            request_id=f"benchmark-{sample}",
        ))
        require(response["similar_hints"], "The create operation did not produce a near-duplicate hint")
        similar.append(elapsed)
        path = service.writer.root / response["rel_path"]
        path.unlink()
        service.writer.reconcile([path])
        before = service.memory_read(node_ids[0], record_usage=False)["content_hash"]
        elapsed, _ = _timer(lambda: service.writer.patch_metadata(
            node_ids[0], {"keywords": [f"benchmark-version-{sample}"]}, expected_hash=before,
        ))
        keywords.append(elapsed)
        recoveries.append(_recover_batch(service, node_ids, sample))
    return {
        "create_with_similar_hints": _stats(similar), "keyword_update": _stats(keywords),
        "three_file_recovery_before_read": _stats(recoveries),
        "file_save_to_index_visibility": _observe_delay(service, details[0]["target_path"], count),
    }


def _size(stage, entries, copies, requests, now, samples, rebuild_samples, mutation_samples):
    with tempfile.TemporaryDirectory(prefix="echomemo-m3-perf-") as directory:
        workspace = Path(directory)
        with patch.object(tempfile, "tempdir", str(workspace)):
            writer = isolated_writer(stage, workspace)
            _expand(writer, entries, copies)
            with EchoMemoService(writer.config, writer.modules, now=lambda: now) as service:
                with writer.read_snapshot() as db:
                    count = db.execute("SELECT count(*) FROM nodes").fetchone()[0]
                    index_bytes = db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
                require(count == copies * len(entries), "The performance copy has unexpected index coverage")
                requests = [requests[sample % len(requests)] for sample in range(samples)]
                service._search(**requests[0], top_k=5, record_usage=False)
                service.memory_boot()
                recall = [_timer(lambda: service._search(**request, top_k=5, record_usage=False))[0]
                          for request in requests]
                boot = [_timer(service.memory_boot)[0] for _ in range(samples)]
                rebuild = [_timer(service.writer.rebuild)[0] for _ in range(rebuild_samples)]
                return {
                    "copies": copies, "indexed_nodes": count, "index_page_bytes": index_bytes,
                    "warm_recall": _stats(recall), "warm_boot": _stats(boot), "full_index_rebuild": _stats(rebuild),
                    **_mutations(service, entries, mutation_samples),
                }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("stage", type=Path)
    cli.add_argument("pack", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--copies", type=int, default=10)
    cli.add_argument("--samples", type=int, default=30)
    cli.add_argument("--rebuild-samples", type=int, default=5)
    cli.add_argument("--mutation-samples", type=int, default=5)
    args = cli.parse_args()
    if args.copies < 2 or min(args.samples, args.rebuild_samples, args.mutation_samples) < 1:
        cli.error("Use at least two copies and positive sample counts")
    frozen, digest = _load_frozen(args.pack)
    provenance, _, entries = _snapshot_metadata(args.stage)
    require(provenance == frozen["provenance"], "The benchmark candidate does not match the freeze")
    requests = [case["request"] for case in frozen["cases"]]
    result = {
        "freeze_sha256": digest, "provenance": provenance, "platform": platform.platform(),
        "processor": platform.processor(), "python": platform.python_version(),
        "boundaries": {
            "warm_recall": "In-process offline service, top 5, usage recording disabled, no model or transport.",
            "warm_boot": "In-process service and valid cache, no CLI startup or transport.",
            "full_index_rebuild": "Full file scan and derived publication inside the live Writer; Windows disk cache warm.",
            "create_with_similar_hints": "Create request through service, including journaling, index update and hints.",
            "keyword_update": "Locked keyword patch through SQLite publication; single document re-tokenization.",
            "three_file_recovery_before_read": "After deliberate interruption at the first file, same-process recovery through acquisition of a read snapshot.",
            "file_save_to_index_visibility": "File close to searchable snapshot, default watchdog debounce, polled every 5 ms.",
        },
        "runs": [_size(args.stage, entries, copies, requests, datetime.fromisoformat(frozen["now"]), args.samples,
                       args.rebuild_samples, args.mutation_samples) for copies in (1, args.copies)],
    }
    _write_new(args.output, _json_bytes(result))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
