"""Verify the reader, index, writer and watcher on a disposable corpus."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from echomemo.config import load_config
from echomemo.markdown import parse_markdown
from echomemo.modules import ModuleRegistry
from echomemo.watcher import MemoryWatcher
from echomemo.writer import WriteError, Writer

from benchmark_support import MODULES, candidate_manifest, prepare_candidate


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def isolated_writer(stage, workspace):
    config_path = prepare_candidate(stage, workspace)
    return Writer(load_config(config_path, use_environment=False), modules=ModuleRegistry.load(MODULES))


def verify_index(writer, entries):
    with writer.read_snapshot() as db:
        nodes = {
            node_id: (path, folder, layer, group, pinned, content_hash, body)
            for node_id, path, folder, layer, group, pinned, content_hash, body in db.execute("""
                SELECT node_id, rel_path, folder, layer, topic_group, pinned, content_hash, body_markdown FROM nodes
            """)
        }
        mounts = set(db.execute("SELECT child_id, topic_id FROM node_topics"))
        fts_nodes = db.execute("SELECT node_id FROM nodes_fts").fetchall()
        sections = {}
        for node_id, idx, section in db.execute("""
            SELECT node_id, section_idx, substr(body_markdown,start_offset+1,end_offset-start_offset)
            FROM node_sections JOIN nodes USING(node_id) ORDER BY node_id, section_idx
        """):
            sections.setdefault(node_id, []).append((idx, section))
    require(len(fts_nodes) == len(nodes) and set(fts_nodes) == {(node_id,) for node_id in nodes},
            "FTS coverage differs from node coverage")
    require(len(nodes) == len(entries) and set(nodes) == {row["target_id"] for row in entries},
            "Indexed IDs differ from the candidate")
    require(mounts == {(row["target_id"], topic) for row in entries for topic in row["topics"]},
            "Indexed topic attachments differ from the candidate")

    for row in entries:
        node_id = row["target_id"]
        path, folder, layer, group, pin, full_hash, body = nodes[node_id]
        expected_pin = "false" if row["pinned"] is False else row["pinned"]
        expected = (row["target_path"], row["target_path"].split("/")[0], row["layer"], row["group"] or "", expected_pin)
        require((path, folder, layer, group, pin) == expected, f"Indexed metadata differs for {node_id}")
        raw = (writer.root / path).read_bytes()
        require(full_hash == sha256(raw).hexdigest() == row["file_sha256"], f"Full-file hash differs for {node_id}")
        require(sha256(body.encode("utf-8")).hexdigest() == row["body_sha256"], f"Indexed body differs for {node_id}")
        document = parse_markdown(raw, path, writer.modules)
        expected_sections = [(section.section_idx, document.read_section(section_idx=section.section_idx))
                             for section in document.sections]
        require(sections.get(node_id, []) == expected_sections, f"Indexed section slices differ for {node_id}")


def move_detail(writer, row):
    source = writer.root / row["target_path"]
    target = writer.root / "04_Games" / "moved-detail.md"
    target.parent.mkdir()
    initial_scan = Event()

    def reconcile(paths):
        writer.reconcile(paths)
        initial_scan.set()

    watcher = MemoryWatcher(writer.root, reconcile, debounce_seconds=0.05, rescan_seconds=60)
    watcher.start()
    try:
        require(initial_scan.wait(10), "The watcher did not finish its initial scan")
        source.rename(target)
        deadline = monotonic() + 10
        while monotonic() < deadline:
            with writer.read_snapshot() as db:
                location = db.execute("SELECT rel_path FROM nodes WHERE node_id=?", (row["target_id"],)).fetchone()
            if location == (target.relative_to(writer.root).as_posix(),):
                break
            sleep(0.05)
        else:
            raise RuntimeError("The watcher did not publish the cross-directory move")
    finally:
        watcher.stop()
    return {**row, "target_path": target.relative_to(writer.root).as_posix()}


def verify_writes(writer, topic):
    path = writer.root / topic["target_path"]
    initial = parse_markdown(path.read_bytes(), topic["target_path"], writer.modules)
    group = "M1 acceptance"
    change = writer.patch_metadata(initial.id, {"group": group}, expected_hash=initial.content_hash)
    updated = parse_markdown(path.read_bytes(), topic["target_path"], writer.modules)
    require(updated.group == group and updated.body_bytes == initial.body_bytes,
            "Changing the group modified the original body bytes")
    require(updated.content_hash == change.content_hash and updated.sections == initial.sections,
            "Group edit did not preserve the sections and publish the saved hash")
    try:
        writer.patch_metadata(initial.id, {"topics": [initial.id]}, expected_hash=change.content_hash)
    except WriteError as error:
        require(error.code == "topic_nesting_forbidden", f"Unexpected topic nesting error: {error.code}")
    else:
        raise RuntimeError("The writer accepted an invalid topic attachment")
    require(sha256(path.read_bytes()).hexdigest() == change.content_hash, "Rejected nesting changed the file")

    request = {
        "summary": "Storage proof", "keywords": ["proof"], "folder": "04_Games", "title": "M1 disposable detail", "layer": "L_detail", "pinned": "pinned",
        "topics": [initial.id], "content": "## Proof\nQuasarproof\n", "request_id": "m1-acceptance-detail",
    }
    created = writer.write("create", **request)
    require(writer.write("create", **request) == created, "Immediate retry did not return the same receipt")
    return {**topic, "group": group, "file_sha256": change.content_hash}, created, request


def run(stage):
    manifest_bytes, entries = candidate_manifest(stage)
    detail = next(row for row in entries if row["layer"] == "L_detail" and row["topics"])
    topic = next(row for row in entries if row["target_id"] == detail["topics"][0])
    with tempfile.TemporaryDirectory(prefix="echomemo-m1-") as directory:
        workspace = Path(directory)
        with patch.object(tempfile, "tempdir", str(workspace)):
            writer = isolated_writer(stage, workspace)
            initial_rebuild = writer.rebuild()
            verify_index(writer, entries)

            moved = move_detail(writer, detail)
            verify_index(writer, [moved if row is detail else row for row in entries])
            changed, created, request = verify_writes(writer, topic)
            require(writer.indexer.record_usage([created.id], "read_open") == 1, "Usage event was not recorded")

            final_rebuild = writer.rebuild()
            relative = created.rel_path
            added = {
                "target_id": created.id, "target_path": relative, "layer": "L_detail", "group": None,
                "pinned": "pinned", "topics": request["topics"], "file_sha256": created.content_hash,
                "body_sha256": sha256(request["content"].encode("utf-8")).hexdigest(),
            }
            replacements = {moved["target_id"]: moved, changed["target_id"]: changed}
            verify_index(writer, [replacements.get(row["target_id"], row) for row in entries] + [added])
            require(writer.write("create", **request) == created, "Rebuild discarded the write receipt")
            require({hit.node_id for hit in writer.indexer.search("Quasarproof")} == {created.id},
                    "Full-text search did not find the custom-folder detail")
            with writer.read_snapshot() as db:
                count = db.execute("SELECT count(*) FROM usage_events WHERE node_id=?", (created.id,)).fetchone()[0]
            require(count == 1, "Rebuild discarded the usage event")
    return {
        "candidate_manifest_sha256": sha256(manifest_bytes).hexdigest(),
        "originals_verified": len(entries),
        "initial_rebuild_indexed": initial_rebuild.indexed,
        "watcher_moves_verified": 1,
        "body_preserving_topic_edits": 1,
        "topic_nesting_rejected": True,
        "custom_folder_writes_verified": 1,
        "final_rebuild_indexed": final_rebuild.indexed,
        "usage_and_write_receipt_survived_rebuild": True,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("stage", type=Path, help="Corpus with staged/ and manifest.json")
    arguments = cli.parse_args()
    print(json.dumps(run(arguments.stage), indent=2))
