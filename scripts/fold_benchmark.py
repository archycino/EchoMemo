"""Build disposable Fold Studio profiles and measure actual EchoMemo service output."""
import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import tempfile

from ruamel.yaml import YAML

from benchmark_support import MODULES, prepare_candidate
from eval_recall_benchmark import _question_score, _retrieval_scores
from verify_m1 import isolated_writer, verify_index
from echomemo.markdown import parse_markdown, render_markdown
from echomemo.mcp_server import compact_recall
from echomemo.modules import ModuleRegistry
from echomemo.service import EchoMemoService

ROOT = MODULES.parent / "examples/fold"
DATES = dict(A="2022-12-31", B="2023-03-26", C="2023-04-26")
KINDS = "updates extends derives caused_by contradicts succeeds_topic".split()
MODS = ModuleRegistry.load(MODULES)


def dump(path, data):
    path.write_bytes((json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n").encode())


def questions():
    rows = [s.split("|") for s in (ROOT / "判题.md").read_text("utf8").splitlines() if re.match(r"Q\d\d\|", s)]
    assert [r[0] for r in rows] == [f"Q{i:02}" for i in range(1, 49)]
    assert sum(r[1] == "留" for r in rows) == 12
    return rows


def add_role(nodes, phase):
    # Keep the original regression corpus frozen. Release experiences explicitly.
    plan = json.loads((ROOT / "role-releases.json").read_text("utf8"))
    for period in DATES:
        if period > phase:
            break
        for key in plan[period]:
            path, = (ROOT / "role").glob(f"*/{key}.md")
            _, header, body = path.read_text("utf8").split("---", 2)
            meta = YAML(typ="safe").load(header)
            assert meta["id"] == key and (key == "T09" or key not in nodes)
            nodes[key] = path.parent.name, meta, body
    if phase >= "B":
        folder, meta, body = nodes["T09"]
        meta.update(derives=["I06"], updated="2023-03-09")
        nodes["T09"] = folder, meta, body + (
            "\n我还是爱写短句。最近才想明白，交班的人要赶紧照办，学手艺的人却可能想听缘故。"
            "我愿意多等半拍，让眼前的人告诉我需要什么。见 [[I06]]。\n"
        )
    if phase == "C":
        folder, meta, _ = nodes["T08"]
        meta.update(updated="2023-04-22")
        nodes["T08"] = folder, meta, (
            "## 近期补充与校准\n\n转述带上馆名和落款。两张通知相抵，先向两处核实，"
            "核清前明说待定。四月二十一日的约定见 [[R05]]。旧日按收件顺序作答的办法已撤回。\n"
        )


def build(stage, phase, variant):
    stage.mkdir(parents=True)
    dates = json.loads((ROOT / "releases.json").read_text("utf8"))
    nodes = {}
    for path in sorted((ROOT / "Memory").glob("*/*.md")):
        key = path.stem
        if dates[key] > DATES[phase] or (variant == "write" and key == "J04") or (variant == "missing" and key == "P02"):
            continue
        _, header, body = path.read_text("utf8").split("---", 2)
        meta = YAML(typ="safe").load(header)
        assert key == meta["id"] and key not in nodes
        nodes[key] = (path.parent.name, meta, body)
    def edit(key):
        return nodes[key][1]
    if variant == "role":
        add_role(nodes, phase)
    elif variant == "dream":
        edit("X02")["topics"] = ["T04"]
        edit("X03").pop("topics")
        edit("P03").pop("updates")
        edit("T01").pop("succeeds_topic")
        edit("T02").pop("status")
        edit("P01")["topics"] = ["T02"]
    elif variant == "cut":
        edit("J04")["updates"] = ["P09"]
        edit("P03").pop("updates")
    elif variant == "cycle":
        edit("P01")["updates"] = ["P03"]
    elif variant == "wide":
        for i in range(64):
            key = f"W{i:02}"
            nodes[key] = ("02_Notes", dict(id=key, title=f"分台{i}", summary="独立分台", keywords=["分台"], updates=["P01"]), f"第{i}桌单独交接。")
    elif variant == "foreign":
        nodes = {"P03": ("02_Notes", dict(id="P03", title="外馆紫帆", summary="外馆独用", keywords=["紫帆"]), "外馆暗红柜。")}
    elif variant == "local-gap":
        del nodes["P03"]
    entries, edges = [], set()
    for key, (folder, meta, body) in nodes.items():
        rel = f"{folder}/{key}.md"
        raw = ((ROOT / "Memory" / rel).read_bytes() if variant == "full"
               else render_markdown(meta, body.lstrip("\n")))
        doc = parse_markdown(raw, rel, MODS)
        assert not (doc.warnings or doc.missing_fields), (key, doc.warnings, doc.missing_fields)
        assert doc.layer != "L_topic" or doc.snapshot, key
        for kind in KINDS + ["topics", "wikilink"]:
            targets = doc.wikilinks if kind == "wikilink" else meta.get(kind, [])
            assert len(set(targets)) == len(targets)
            for target in targets:
                assert target in nodes or (variant, target) in [("missing","P02"), ("local-gap","P03")], (key, target)
                if kind == "topics":
                    assert target.startswith("T")
                edges.add((key, target, kind))
        dest = stage / "staged" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        entries.append(dict(target_path=rel, target_id=key, layer=doc.layer, group=doc.group,
                            pinned=doc.pinned, topics=doc.topics, file_sha256=sha256(raw).hexdigest(),
                            body_sha256=sha256(doc.body_bytes).hexdigest()))
    dump(stage / "manifest.json", dict(entries=entries))
    return entries, edges


def run(out, phase, stage, entries, edges):
    rows, scores, traces = [], [], {}
    ids = {e["target_id"] for e in entries}
    now = datetime.fromisoformat(DATES[phase] + "T12:00:00+08:00")
    with tempfile.TemporaryDirectory() as tmp:
        writer = isolated_writer(stage, Path(tmp))
        verify_index(writer, entries)
        with writer.read_snapshot() as db:
            indexed = set(db.execute("SELECT src_id,dst_id,rel_type FROM node_relations"))
        # The frozen fixture includes a retired conflict annotation. Keep it as source history only.
        expected = {e for e in edges if e[2] not in {"topics", "contradicts"}}
        assert expected == indexed, expected ^ indexed
        print(phase, len(ids), Counter(e[2] for e in edges), "indexed", Counter(e[2] for e in indexed))
        with EchoMemoService(writer.config, writer.modules, now=lambda: now) as service:
            if phase == "C":
                probes = {}
                for word, opts in [("铜铃", {}), ("馆务", {}), ("票桌", {}), ("花格窗", {}),
                                   ("紫缎", {}), ("海星", {}), ("铜铃", {"folder":"03_Journal"})]:
                    page = service.memory_recall(queries=[word], top_k=1, record_usage=False, **opts)
                    probes[word + opts.get("folder", "")] = compact_recall(page)
                probes["逐篇核实"] = [service.memory_read(i, record_usage=False) for i in ("P01","P03","P02","S02","X05","R04","T01")]
                dump(out / "probes.json", probes)
                (out / "boot.txt").write_text(service.memory_boot(), encoding="utf8")
            for q, split, period, query, prompt, route, gold, rule, optional in questions():
                if period != phase and not (phase == "C" and period in "DV"):
                    continue
                assert set(re.findall(r"[A-Z]\d\d", route+" "+gold+" "+optional)) <= ids, q
                if period in "DV" or query == "-":
                    continue
                response = service.memory_recall(queries=query.split(), top_k=5, record_usage=False)
                hits = [h["id"] for h in response["hits"]]
                needed = set(gold.split()) - {"-"}
                entry = route.split(">")[0]
                compact = compact_recall(response)
                traces[q] = dict(response=response, compact=compact, reads=[service.memory_read(i, record_usage=False) for i in hits])
                if needed:
                    scores.append(_question_score(dict(id=q,category=split,gold=[dict(ids=[i]) for i in sorted(needed)]),hits))
                missing = " ".join(sorted(needed-set(hits))) or ("齐" if needed else "缺证题")
                rows.append(f"{q}|{phase}|{' '.join(hits)}|{'是' if entry in hits else '否'}|{missing}|{len(json.dumps(compact,ensure_ascii=False))}")
    dump(out / f"{phase}-trace.json", traces)
    return rows, scores


def prepare_role(stage, out):
    config = prepare_candidate(stage, out)
    config.write_text(
        '[profile]\nenvironment = "dev"\nname = "fold_role"\n'
        '[memory]\ncore_order_ids = ["T11", "T09", "T08"]\ninclude_detail_titles = true\n'
        '[persona]\nself_name = "小笺"\n', encoding="utf8")
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--variant", choices="full role dream cut write cycle missing wide foreign local-gap".split())
    parser.add_argument("--phase", choices=DATES, default="C")
    args = parser.parse_args()
    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    if args.variant:
        if args.phase != "C" and args.variant not in ("full", "role"):
            parser.error("Variants require C")
        build(out / "stage", args.phase, args.variant)
        if args.variant == "role":
            prepare_role(out / "stage", out)
            return
        config = prepare_candidate(out / "stage", out)
        if args.variant == "foreign":
            config.write_text(config.read_text("utf8").replace('"benchmark"', '"foreign"'), encoding="utf8")
        return
    rows, scores = [], []
    for phase in DATES:
        stage = out / phase
        r, s = run(out, phase, stage, *build(stage, phase, "full"))
        rows.extend(r)
        scores.extend(s)
    assert len(rows) == 33 and len(scores) == 32
    metrics = _retrieval_scores(scores)
    dump(out / "scores.json", dict(metrics=metrics, questions=scores))
    print(metrics)
    (out / "排名.md").write_text("# 固定词检索，前五条直接命中\n\n题|期|按返回顺序|含指定入口|缺少的指定证据|响应字符\n---|---|---|---|---|---\n"+"\n".join(sorted(rows))+"\n", encoding="utf8", newline="\n")
    booklet = ["# 折岸纸艺工作室 · 48 题", "", "主持人按编号选择副本，每次只给受测者问题和当期日期。A 为 2022-12-31，B 为 2023-03-26，C 为 2023-04-26。D 用待整理版，V 用指定变体，均沿用 C 日期。整理与边界题由主持人布置环境。", ""]
    for q, split, phase, _, prompt, *_ in questions():
        booklet.append(f"- **{q}** 〔{phase} · {split}〕 {prompt}")
    (out / "试题.md").write_text("\n".join(booklet)+"\n", encoding="utf8", newline="\n")
    for split, name in [("开","开发"), ("留","预留")]:
        (out / f"{name}问题.txt").write_text("\n".join(r[4] for r in questions() if r[1]==split), encoding="utf8")
    inputs = sorted(p for p in ROOT.rglob("*") if p.is_file() and
                    (p.name in {"判题.md","releases.json"} or "Memory" in p.parts))
    dump(out / "freeze.json", {p.relative_to(ROOT).as_posix():sha256(p.read_bytes()).hexdigest() for p in inputs})


if __name__ == "__main__":
    main()
