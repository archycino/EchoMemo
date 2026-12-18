"""Compare two fold_benchmark runs without counting summaries as opened evidence."""

import argparse
import json
from pathlib import Path

from fold_benchmark import questions


def size(value):
    return len(json.dumps(value, ensure_ascii=False))


def load(root):
    return {q: row for phase in "ABC"
            for q, row in json.loads((root / f"{phase}-trace.json").read_bytes()).items()}


def compare(before, after):
    if (before / "freeze.json").read_bytes() != (after / "freeze.json").read_bytes():
        raise ValueError("Fixture changed")
    old, new = load(before), load(after)
    gold = {q: set(ids.split()) - {"-"} for q, _, _, _, _, _, ids, _, _ in questions()}
    if old.keys() != new.keys():
        raise ValueError("Question set changed")
    for q in sorted(old):
        a, b = old[q], new[q]
        for page in ("response", "compact"):
            delivery = {"supplements", "older_to_newer", "intermediate_titles", "paths_truncated"}
            if ({k: v for k, v in b[page].items() if k not in delivery}
                    != {k: v for k, v in a[page].items() if k not in delivery}):
                raise ValueError(f"{q} changed outside update delivery in {page}")
        hits = {h["node_id"] for h in b["compact"]["hits"]}
        extra = {h["id"] for h in b["compact"].get("supplements", []) if h.get("summary")}
        yield dict(id=q, added=sorted(extra), needed=sorted(extra & gold[q]),
                   preview_complete=bool(gold[q]) and gold[q] <= hits | extra,
                   direct_complete=bool(gold[q]) and gold[q] <= hits,
                   before=size(a["compact"]), after=size(b["compact"]),
                   reads_before=size(a["reads"]), reads_after=size(b["reads"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    print(json.dumps(list(compare(args.before, args.after)), ensure_ascii=False, indent=2))
