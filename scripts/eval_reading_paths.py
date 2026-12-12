"""Run synthetic reading histories against a disposable Fold Studio C profile."""
import argparse
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
import tempfile

from echomemo.config import load_config
from echomemo.service import EchoMemoService
from fold_benchmark import build, DATES, dump, MODS, prepare_role
from compare_reading_paths import compare
from reading_paths import Batch, after_read, learn, replay


def sample():
    # Separate visits, including indirect revisits, a changed destination and cold starts.
    train = ["L01 L02 L03", "L01 L02 L03", "L04 L05 L06", "L04 J08 L06", "L04 J09 L06",
             "L07 L08", "J06 J07", "J11 J12", "L09 L03", "L10 L03"]
    test = ["L01 L03", "L04 L06", "L07 L08", "J06 J07", "J11 J09",
            "L09 L03", "J01 L10", "L01 L02"]
    events = [Batch(n * 100 + j, "fold-C", str(n), "active", (key,))
              for n, path in enumerate(train + test) for j, key in enumerate(path.split())]
    return events, len(train) * 100


def run():
    events, cutoff = sample()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        build(root / "stage", "C", "role")
        cfg = load_config(prepare_role(root / "stage", root), use_environment=False)
        now = datetime.fromisoformat(DATES["C"] + "T12:00:00+08:00")
        with EchoMemoService(cfg, MODS, now=lambda: now) as service:
            with service.writer.read_snapshot() as db:
                titles = dict(db.execute("SELECT node_id,title FROM nodes WHERE status='active'"))

            def read(key):
                return service.memory_read(key, record_usage=False)

            result = replay(events, cutoff, "fold-C", titles, read)
            result["policies"] = compare(events, cutoff, titles, read, stops=("L01", "L04", "J11", "J01"))
            # Independent scenario: finish the paper trial and put away unused sheets.
            # No future target is supplied to after_read. Verify the evidence separately.
            past = [Batch(i, "fold-C", "visit", "active", (key,))
                    for i, key in enumerate(("L04", "X06"))]
            source = read("L04")
            def preview(snapshot, cuts=()):
                one, hot = learn(past, "fold-C", set(snapshot), 1)
                three, _ = learn(past, "fold-C", set(snapshot), 3)
                return after_read((one, three, hot), snapshot, [source], cuts=cuts)[1]["three"]

            card = preview(titles)
            assert card and card["id"] == "X06"
            evidence = read(card["id"])
            assert not set(t["id"] for t in source["topics"]) & set(t["id"] for t in evidence["topics"])
            result["separate_check"] = dict(
                source=source["id"], card=card, manually_checked_body=evidence["body"],
                hidden=preview({k: v for k, v in titles.items() if k != "X06"}),
                cut=preview(titles, [("L04", "X06")]),
            )
            result.update(synthetic=True, cutoff=cutoff, events=list(map(asdict, events)))
            return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    dump(parser.parse_args().output, run())
