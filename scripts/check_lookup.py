"""Replay lookup and a fresh MCP process on Fold C. Print fictional evidence as JSONL."""
import argparse
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import sys
import tempfile
from time import perf_counter

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from benchmark_support import disposable_environment, prepare_candidate
from fold_benchmark import build
from echomemo.markdown import parse_markdown


@asynccontextmanager
async def connection(root, config):
    server = StdioServerParameters(command=sys.executable, env=disposable_environment(root),
        args=["-X", "utf8", "-m", "echomemo.cli", "mcp", "--config", str(config), "--offline"])
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        init = await client.initialize()
        tools = (await client.list_tools()).tools
        assert "dev/benchmark" in init.instructions and len(tools) == 6
        print(json.dumps([t.name for t in tools]))

        async def call(name, error=None, **args):
            start = perf_counter()
            response = await client.call_tool(name, args)
            elapsed = round(1000 * (perf_counter() - start), 1)
            text = response.content[0].text
            result = response.structured_content if error else text if name == "memory_boot" else json.loads(text)
            print(json.dumps([name, args, result, len(text.encode()), elapsed], ensure_ascii=False))
            assert response.is_error == bool(error), result
            if error:
                assert result["code"] == error
            return result
        yield call


async def replay(root, *, lookup_only=False):
    stage = root / "fixture"
    build(stage, "C", "full")
    config = prepare_candidate(stage, root)
    async with connection(root, config) as call:
        boot = await call("memory_boot")
        assert "查询和提示会外发" not in boot and "memory_browse" not in boot
        bad = await call("memory_recall", "invalid_arguments", queries=["花格窗"], catalog="titles")
        assert "memory_browse" in bad["message"]
        await call("memory_recall", "vector_unavailable", queries=["花格窗"], method="vector")
        assert (await call("memory_browse"))["catalog"]
        lookup = await call("memory_recall", queries=["花格窗"])
        assert "T01" in str(lookup) and "T02" in str(lookup)
        await call("memory_read", node_id="T02")
        await call("memory_read", node_id="T01")
        members = await call("memory_browse", topics=["T01"], scope="self")
        target = members["catalog"][0]["node_id"]
        assert (await call("memory_read", node_id=target))["node_id"] == target
        await call("memory_recall", queries=["侧门"])
        rain = await call("memory_read", node_id="J12")
        assert "窄廊" in rain["body"] and "送货车" in rain["body"]
        if not lookup_only:
            old = {i: await call("memory_read", node_id=i) for i in ("P01", "P03", "P02")}
            receipt = await call("memory_write", mode="create", title="北馆换凭证", date="2026-12-09",
                                 content="12 月 14 日起改用电子凭证，星期和地点沿用。",
                                 keywords=["电子凭证"], summary="北馆下周换凭证。", topics=["T01"], updates=["P03"])

    if not lookup_only:
        async with connection(root, config) as call:
            await call("memory_boot")
            await call("memory_recall", queries=["花格窗", "电子凭证"])
            current = await call("memory_read", node_id="P03")
            assert current["expected_hash"] == old["P03"]["content_hash"]
            new = await call("memory_read", node_id=current["updated_by"][0]["id"])
            assert "14 日" in new["body"] and new["node_id"] == receipt["id"]
            assert "晚两天" in (await call("memory_read", node_id="P02"))["body"]

    # Keep volume measurement separate from the original questions.
    for i in range(300):
        path = root / "Memory" / "02_Notes" / f"volume{i}.md"
        path.write_text(f"---\nid: volume{i}\ntitle: 分台{i}\nsummary: 第{i}桌单独交接。\n---\n独立分台", "utf8")
    async with connection(root, config) as call:
        ids, args = [], {"topics_only": False}
        while True:
            page = await call("memory_browse", **args)
            ids.extend(row["node_id"] for row in page["catalog"])
            if not (args := page.get("next")):
                break
        memory = root / "Memory"
        expected = {parse_markdown(p.read_bytes(), p.relative_to(memory)).id
                    for p in memory.rglob("*.md")}
        assert len(ids) == len(expected) == (360 if lookup_only else 361)
        assert set(ids) == expected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lookup-only", action="store_true", help="Skip the write and its follow-up.")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(replay(Path(tmp), lookup_only=args.lookup_only))
