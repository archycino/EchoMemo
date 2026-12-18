"""Exercise the isolated reading trial through real Codex stdio calls, with a scripted local model."""
import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time

import anyio
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from echomemo.config import load_config
from echomemo.reading_paths import hint_fields
from echomemo.mcp_server import _tool_result, compact_recall
from echomemo.service import EchoMemoService
from fold_benchmark import build, DATES, dump, MODS, prepare_role
import probe_codex_binding as host
from reading_trial import PathTrial


def serve(root):
    # One immutable Fold snapshot per connection. Only this scripted experiment
    # guarantees sequential, intentional full reads. Never open a user profile.
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        build(base / "stage", "C", "role")
        cfg = load_config(prepare_role(base / "stage", base), use_environment=False)
        now = datetime.fromisoformat(DATES["C"] + "T12:00:00+08:00")
        with EchoMemoService(cfg, MODS, now=lambda: now) as service:
            with service.writer.read_snapshot() as db:
                titles = dict(db.execute("SELECT node_id,title FROM nodes WHERE status='active'"))

            async def listing(context, params):
                return types.ListToolsResult(tools=[types.Tool(
                    name="memory_read", description="Read one Fold document.",
                    inputSchema=dict(type="object", properties={"node_id": {"type": "string"}},
                                     required=["node_id"], additionalProperties=False),
                    annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False),
                ), types.Tool(
                    name="memory_recall", description="Find Fold documents.",
                    inputSchema=dict(type="object", properties={"query": {"type": "string"}},
                                     required=["query"], additionalProperties=False),
                    annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False),
                )])

            async def call(context, params):
                raw = (params.meta or {}).get("threadId")
                session = sha256(raw.encode()).hexdigest() if isinstance(raw, str) and raw.strip() else None
                key = (params.arguments or {}).get("node_id")
                doc = service.memory_read(key) if params.name == "memory_read" and key in titles else None
                if params.name == "memory_recall":
                    doc = service.memory_recall(queries=[params.arguments["query"]], scope="self", top_k=1)
                db = sqlite3.connect(root / "trial.db")
                try:
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        state = json.loads(db.execute("SELECT data FROM trial").fetchone()[0])
                        trial = PathTrial(state, minimum=state["minimum"])
                        if params.name == "memory_recall":
                            # Match reading_store: observe internal IDs before projecting MCP cards.
                            trial.observe(session, doc)
                            doc = compact_recall(doc)
                            kind, cards = "recall", []
                        else:
                            kind, cards = trial.complete(
                                session, time.time(), [doc] if doc else [], titles, origin="active")
                        counts = state.setdefault("counts", {})
                        counts[kind] = counts.get(kind, 0) + 1
                        db.execute("UPDATE trial SET data=?", (json.dumps(state),))
                finally:
                    db.close()
                if not doc:
                    return _tool_result({"code": "unavailable"}, is_error=True)
                doc.update(hint_fields(cards))
                return _tool_result(doc)

            server = Server("fold-trial", on_list_tools=listing, on_call_tool=call)

            async def run():
                async with stdio_server() as (r, w):
                    await server.run(r, w, server.create_initialization_options())

            anyio.run(run)


def probe(root, binary, minimum):
    steps = {name: ("memory_read", {"node_id": key}) for name, key in
             dict(source="L04", target="X06", again="X06", next="L07", last="L08").items()}
    steps["find"] = ("memory_recall", {"query": "灰抽屉"})
    db = sqlite3.connect(root / "trial.db")
    db.execute("CREATE TABLE trial(data TEXT)")
    db.execute("INSERT INTO trial VALUES (?)", (json.dumps(dict(minimum=minimum)),))
    db.commit()
    db.close()
    rows = []

    def read(app, thread, step, expected=()):
        item = host.run_turn(app, thread, step)
        doc = host.fixture_result(item["result"])
        cards = doc.get("previously_read_after", [])
        rows.append(dict(opened=doc["id"], cards=cards))
        if doc["id"] != steps[step][1]["node_id"] or [c["id"] for c in cards] != list(expected):
            raise RuntimeError(f"unexpected read or suggestions at {step}")

    def state():
        conn = sqlite3.connect(root / "trial.db")
        try:
            return json.loads(conn.execute("SELECT data FROM trial").fetchone()[0])
        finally:
            conn.close()

    with host.loopback_model(steps) as model:
        env = host.isolated_environment(root)
        host.write_settings(root, model.server_port, host.SERVER, sys.executable,
                            ["-X", "utf8", str(Path(__file__).resolve()), "--fixture", str(root)], required=True)
        with host.AppServer(binary, root, env, 30) as app:
            app.initialize()
            for _ in range(minimum):
                thread = app.call("thread/start", {})["thread"]["id"]
                read(app, thread, "source")
                read(app, thread, "target")
            thread = app.call("thread/start", {})["thread"]["id"]
            read(app, thread, "source", ["X06"])
            before = state()["edges"]
        with host.AppServer(binary, root, env, 60, tool_names={"memory_read", "memory_recall"}) as app:
            app.initialize()
            resumed = app.call("thread/resume", {"threadId": thread})["thread"]["id"]
            assert resumed == thread
            for step in ("target", "again", "next", "last"):
                read(app, resumed, step)
            final = state()
            fresh = app.call("thread/start", {})["thread"]["id"]
            found = host.fixture_result(host.run_turn(app, fresh, "find")["result"])
            assert found["hits"][0]["node_id"] == "X06"
            read(app, fresh, "source")
            read(app, fresh, "target")
            independent = state()["edges"]["L04"]["X06"]
            assert independent > before["L04"]["X06"]
    assert final["counts"] == {"active": 2 * minimum + 3, "guided": 2}
    assert before == {"L04": {"X06": .8 if minimum == 1 else 1.56}}
    assert final["edges"] == {**before, "L07": {"L08": .8}}
    return dict(minimum=minimum, scripted=True, resumed=True, rows=rows, before=before,
                after_resume=final["edges"], counts_through_resume=final["counts"],
                after_independent_recall=independent)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--minimum", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()
    if args.fixture:
        serve(args.fixture)
    elif args.out:
        with tempfile.TemporaryDirectory() as tmp:
            dump(args.out, probe(Path(tmp), shutil.which("codex.exe") or shutil.which("codex"), args.minimum))
    else:
        parser.error("--out required")
