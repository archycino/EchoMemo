"""Compare literal and semantic matching on generated fiction only. See CONTRIBUTING.md."""
import argparse
from getpass import getpass
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from echomemo.config import load_config
from echomemo.modules import ModuleRegistry
from echomemo.service import EchoMemoService
from semantic_trial import Endpoint, Trial, Unavailable

NOTES = [
    ("pine", "松针通知", "雨天寄存湿伞", "旧安排在东门。", ""),
    ("reed", "芦苇通知", "调整雨具保管处", "下雨时，把滴水的伞交给西廊值班员，取回凭蓝牌。", "updates: [pine]"),
    ("elm", "榆树通知", "雨具借用", "没有带伞可在南门借，凭黄牌。", ""),
    ("oak", "橡树通知", "行李寄存", "旅行箱在东门托管，取回凭红牌。", ""),
    ("lake", "湖畔值班", "处理走散的孩子", "带到钟楼，联系监护人。", ""),
    ("hill", "山坡值班", "拾到无人认领的物品", "送往茶室登记。", ""),
    ("moon", "月台记录", "夜间散场安排", "末班车开走后，滞留旅客在北厅等候接驳车。", ""),
    ("sun", "日台记录", "夜间散场安排", "自行车停在北厅外，请从侧门推行。", ""),
]
CASES = [
    ("原词", "芦苇通知", "reed"),
    ("原词", "湖畔值班", "lake"),
    ("改述", "小朋友找不到爸爸妈妈了，应该领去哪里", "lake"),
    ("改述", "赶不上最后一趟公交还能在哪儿搭便车", "moon"),
    ("干扰", "我带来的伞想暂时放一下，走时怎么拿回来", "reed"),
    ("干扰", "想临时借一把伞挡雨", "elm"),
]


def fixture(root):
    path = root / "config.toml"
    path.write_text('[profile]\nenvironment="dev"\nname="fiction"\n[memory]\ntimezone="Asia/Hong_Kong"\n',
                    encoding="utf8")
    folder = root / "Memory/02_Notes"
    folder.mkdir(parents=True)
    for key, title, summary, body, extra in NOTES:
        (folder / (key + ".md")).write_text(
            f"---\nid: {key}\ntitle: {title}\nsummary: {summary}\n{extra}\n---\n{body}\n", encoding="utf8")
    return EchoMemoService(load_config(path), ModuleRegistry.load(Path(__file__).resolve().parents[1] / "modules.toml"))


def measure(client, action):
    calls, tokens, start = client.calls, client.tokens, perf_counter()
    result = action()
    return dict(ms=round(1000 * (perf_counter() - start), 2), calls=client.calls - calls,
                tokens=None if client.tokens is None or tokens is None else client.tokens - tokens, result=result)


def run(client, prefix):
    with TemporaryDirectory() as temp:
        root = Path(temp)
        with fixture(root) as service:
            trial = Trial(service, root / "cache.json", client, prefix=prefix)
            report = dict(build=measure(client, trial.build), cases=[])
            for kind, query, target in CASES:
                case = dict(kind=kind, query=query, target=target)
                for literal in (True, False):
                    stats = measure(client, lambda: trial.search(query, literal=literal))
                    result = stats.pop("result")
                    if not literal and result["mode"] != "semantic":
                        raise Unavailable(result["reason"])
                    hits = result["hits"]
                    ids = [h["id"] for h in hits]
                    reads = []
                    stats["updates"] = [[h["id"], u["id"]] for h in hits for u in h["superseded_by"]]
                    if hits:
                        first = service.memory_read(ids[0], record_usage=False)
                        reads.append([ids[0], first["body"]])
                        for update in first["superseded_by"]:
                            key = update["id"]
                            reads.append([key, service.memory_read(key, record_usage=False)["body"]])
                    case[result["mode"]] = dict(stats, ids=ids, reads=reads)
                report["cases"].append(case)
            report["controls"] = {}
            for query in ("reed", "明天的牙医预约几点开始"):
                controls = report["controls"][query] = {}
                for mode in ("literal", "semantic"):
                    result = trial.search(query, literal=mode == "literal")
                    if result["mode"] != mode:
                        raise Unavailable(result["reason"])
                    controls[mode] = [h["id"] for h in result["hits"]]
            report["direct_id"] = service.memory_read("reed", record_usage=False)["body"]
            note = root / "Memory/02_Notes/reed.md"
            note.write_text(note.read_text("utf8").replace("蓝牌", "绿牌"), encoding="utf8")
            report["after_edit"] = trial.search("芦苇通知")["reason"]
            report["update"] = measure(client, trial.build)
            report["unchanged"] = measure(client, trial.build)
            refreshed = trial.search("芦苇通知")
            if refreshed["mode"] != "semantic":
                raise Unavailable(refreshed["reason"])
            report["updated_ids"] = [h["id"] for h in refreshed["hits"]]
            report["updated_read"] = service.memory_read("reed", record_usage=False)["body"]
            assert "绿牌" in report["updated_read"]
            trial.clear()
            return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Full embeddings endpoint")
    parser.add_argument("model")
    parser.add_argument("--prefix", default="")
    parser.add_argument("--key", action="store_true", help="Prompt privately for a bearer token")
    parser.add_argument("--send-fiction", action="store_true")
    args = parser.parse_args()
    client = Endpoint(args.url, args.model)
    print(f"Destination {args.url}, model {args.model}. Only generated titles, keywords, summaries, snapshots, headings, bodies "
          f"and questions (prefix {args.prefix!r}). No user library or shared content.", file=sys.stderr)
    if not args.send_fiction:
        parser.exit(message="No request sent. Use --send-fiction to authorize this run.\n")
    if args.key:
        client.key = getpass()
        if not client.key:
            parser.error("Missing key")
    try:
        print(json.dumps(run(client, args.prefix), ensure_ascii=False, indent=2))
    except Unavailable as error:
        parser.exit(1, str(error) + "\n")
