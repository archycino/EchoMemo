"""Compare optional cards on identical frozen reads. No model decisions are simulated."""
from collections import Counter
from itertools import product
import json

from reading_trial import PathTrial
from echomemo.reading_paths import hint_fields


def compare(events, cutoff, titles, read, stops=()):
    # Reuse the original chronological split. Include terminal controls separately.
    train = [e for e in events if e.time < cutoff]
    later = [e for e in events if e.time >= cutoff]
    assert len({e.role for e in events}) == 1
    assert not {e.session for e in train} & {e.session for e in later}
    assert all(e.origin == "active" and len(e.opened) == 1 for e in events)
    docs = {key: read(key) for key in {e.opened[0] for e in events} | set(stops)}
    sessions = {}
    for e in later:
        sessions.setdefault(e.session, []).append(e.opened[0])
    assert all(len(pair) == 2 for pair in sessions.values())
    cases = list(sessions.values()) + [[key, None] for key in stops]
    rows = []
    online = []
    for depth, minimum, limit in product((1, 3), (1, 2), (1, 2)):
        policy = dict(depth=depth, minimum=minimum, limit=limit)
        trial = PathTrial({}, **policy)
        live = PathTrial({}, **policy)
        skipped, shown = 0, 0
        for e in train:
            trial.complete(e.session, e.time, [docs[e.opened[0]]], titles,
                           origin="active", offer=False)
            kind, cards = live.complete(e.session, e.time, [docs[e.opened[0]]], titles,
                                        origin="active")
            skipped += kind == "guided"
            shown += len(cards)

        def pairs(model):
            return {(a, b) for a, scores in model.edges.items() for b in scores}

        # Same predetermined reads, now displaying cards during training. Any
        # excluded read here was independently planned, so this measures lost learning.
        online.append(dict(**policy, shown=shown, excluded_reads=skipped,
                           missing_pairs=sorted(pairs(trial) - pairs(live))))
        counts = Counter(cards=0, hits=0, stop_cards=0, bytes=0)
        choices = []
        live_choices = []
        for n, (source, target) in enumerate(cases):
            _, cards = trial.complete(f"test-{n}", cutoff, [docs[source]], titles, origin="evaluation")
            _, live_cards = live.complete(f"test-{n}", cutoff, [docs[source]], titles, origin="evaluation")
            live_choices.append([c["id"] for c in live_cards])
            ids = [card["id"] for card in cards]
            choices.append(ids)
            counts["cards"] += len(ids)
            counts["hits"] += int(target in ids)
            counts["stop_cards"] += len(ids) if target is None else 0
            if cards:
                extra = json.dumps(hint_fields(cards), ensure_ascii=False)
                counts["bytes"] += len(extra.encode())
        online[-1].update(cards=sum(map(len, live_choices)), choices=live_choices,
                          hits=sum(target in ids for (_, target), ids in zip(cases, live_choices)))
        rows.append(dict(**policy, **counts, choices=choices))
    return dict(cases=cases, rows=rows, online=online)
