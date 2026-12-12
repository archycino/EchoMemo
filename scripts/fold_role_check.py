"""Inspect real Boot and prepare matched catalog cards outside the role."""
import argparse
from copy import deepcopy
from datetime import datetime
import json
import re
from pathlib import Path
import tempfile
import unicodedata

from echomemo.config import load_config
from echomemo.installer import _BOOT_ONLY
from echomemo.mcp_server import compact_recall
from echomemo.service import EchoMemoService
from fold_benchmark import DATES, MODS, ROOT, build, dump, prepare_role, verify_index


def pairs(text):
    normalized = unicodedata.normalize("NFKC", text)
    return set(re.findall(r"(?=([㐀-䶿一-鿿]{2}))", normalized))


def check(out):
    out.mkdir(parents=True, exist_ok=False)
    rows = [s.split("|") for s in (ROOT / "角色判题.md").read_text("utf8").splitlines()
            if re.match(r"H\d\d\|", s)]
    assert len(rows) == 20 and sum(r[2] == "Z" for r in rows) == 8
    (out / "入口提醒.txt").write_bytes(_BOOT_ONLY)
    dump(out / "问句.json", [r[3] for r in rows])
    hints = json.loads((ROOT / "reading-cues.json").read_text("utf8"))
    for phase, day in DATES.items():
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            entries, _ = build(root / "stage", phase, "role")
            paths = {e["target_id"]:root/"stage"/"staged"/e["target_path"] for e in entries}
            for number, period, group, prompt, ids, _ in rows:
                if period == phase and group == "Z":
                    for key in ids.split():
                        overlap = pairs(prompt) & pairs(paths[key].read_text("utf8"))
                        assert not overlap, (number, key, overlap)
            config = load_config(prepare_role(root / "stage", root), use_environment=False)
            now = datetime.fromisoformat(day + "T12:00:00+08:00")
            with EchoMemoService(config, MODS, now=lambda: now) as service:
                verify_index(service.writer, entries)
                boot = service.memory_boot()
                assert "小笺" in boot and boot.index("[T11]") < boot.index("[T09]") < boot.index("[T08]")
                assert "catalog=" not in boot and "查询和提示会外发" not in boot
                for tool in ("memory_browse", "memory_recall", "memory_read"):
                    assert tool in _BOOT_ONLY.decode() and tool not in boot
                assert "memory_write" in boot and "我爱琢磨" in boot
                assert "隔了快一年" not in boot
                assert ("[I06]" in boot) == (phase >= "B")
                assert ("[I09]" in boot) == (phase == "C")
                assert ("核清前明说待定" in boot) == (phase == "C")
                (out / f"{phase}-boot.txt").write_text(boot, encoding="utf8")
                page = service.memory_browse(topics_only=False, top_k=100)
                assert len(page["catalog"]) == len(entries)
                print(phase, len(entries), len(boot))
                if phase != "C":
                    continue
                # Explicit replay checks tool delivery only. Never score as host choices.
                replay = [compact_recall(service.memory_recall(queries=[term], record_usage=False))
                          for term in ("领班", "铜铃")]
                replay.extend(service.memory_read(i, record_usage=False) for i in ("I03","P01","P03","P02"))
                dump(out / "H11-replay.json", replay)
                assert hints.keys() <= {card["id"] for card in page["catalog"]}
                for mode in ("original", "inline", "separate"):
                    cards = deepcopy(page["catalog"])
                    for card in cards:
                        hint = hints.get(card["id"])
                        if hint and mode == "inline":
                            card["summary"] += " " + hint
                        elif hint and mode == "separate":
                            card["when_to_read"] = hint
                    dump(out / f"{mode}.json", cards)
                    print(mode, len(json.dumps(cards, ensure_ascii=False)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    check(parser.parse_args().output)
