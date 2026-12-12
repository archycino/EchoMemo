"""Offline only. Replay ordered, completed batches from one isolated role snapshot."""
from collections import Counter, defaultdict
from dataclasses import dataclass

from echomemo.reading_paths import delivered_ids, predecessors, reinforce


@dataclass(frozen=True)
class Batch:
    time: int  # seconds, ordered by completion
    role: str  # unique library + reader + source, never a display name
    session: str | None
    origin: str
    opened: tuple[str, ...]  # successful full reads only, one atomic batch
    shown: tuple[str, ...] = ()  # only path cards actually sent with this batch


def segments(events, role, visible, origins=None):
    """Break on ambiguous or excluded activity so it cannot bridge two reads."""
    histories = defaultdict(list)
    shown = defaultdict(set)
    previous = None
    for event in events:
        if previous is not None and event.time < previous:
            raise ValueError("unordered batches")
        previous = event.time
        if not role.strip() or event.role != role or not (event.session or "").strip():
            histories.clear()
            continue
        history = histories[event.session]
        targets = set(event.opened)
        guided = bool(targets & shown[event.session])
        shown[event.session].update(event.shown)
        if origins is not None:
            origins["guided" if guided else event.origin] += 1
        if guided or event.origin != "active" or not targets or not targets <= visible:
            history.clear()
            continue
        if history and event.time - history[-1][0] > 1800:
            history.clear()
        yield history, targets
        history.append((event.time, targets))


def learn(events, role, visible, depth, *, origins=None):
    """Rebuild on the current visible snapshot. No stored edges or text."""
    if depth not in (1, 3):
        raise ValueError("expected one or three batches")
    weights = defaultdict(Counter)
    popular = Counter()
    for history, targets in segments(events, role, visible, origins):
        popular.update(targets)
        for source, relevance in predecessors([batch for _, batch in history], targets, depth):
            reinforce(weights[source], targets, relevance)
    return weights, popular


def suggestions(models, titles, sources, excluded):
    one, three, popular = models
    cards = {}
    for name, model, why in (
        ("popular", None, "过去主动读得较多"),
        ("previous", one, "过去读完本批中的某篇后，下一批打开过"),
        ("three", three, "过去读过本批中的某篇后，稍后也打开过"),
    ):
        scores = popular if model is None else sum(
            (model.get(i, Counter()) for i in sorted(sources)), Counter()
        )
        candidates = (scores.keys() & titles.keys()) - excluded - sources
        best = min(candidates, key=lambda i: (-scores[i], i), default=None)
        cards[name] = dict(id=best, title=titles[best], reason=why) if best else None
    return cards


def after_read(models, titles, documents, seen=(), cuts=()):
    """Use only the completed reads and the same frozen role snapshot as training."""
    sources = {doc["id"] for doc in documents}
    if not sources or not sources <= titles.keys():
        raise ValueError("read outside the visible snapshot")
    seen = set(seen) | sources
    explicit = (set(delivered_ids(documents)) & titles.keys()) - seen
    excluded = seen | explicit | {b for a, b in cuts if a in sources}
    return explicit, suggestions(models, titles, sources, excluded)


def replay(events, cutoff, role, titles, read, cuts=()):
    """Frozen split. All arms retain the same explicit links and at most one extra card."""
    if any(a.time > b.time for a, b in zip(events, events[1:])):
        raise ValueError("unordered batches")
    visible = set(titles)
    before = [e for e in events if e.time < cutoff]
    after = [e for e in events if e.time >= cutoff]
    if {e.session for e in before if e.role == role and (e.session or "").strip()} & {
        e.session for e in after if e.role == role and (e.session or "").strip()
    }:
        raise ValueError("session straddles cutoff")
    origins = Counter()
    one, popular = learn(before, role, visible, 1, origins=origins)
    three, _ = learn(before, role, visible, 3)
    rows = []
    for history, targets in segments(after, role, visible):
        if not history:
            continue
        seen = set().union(*(batch for _, batch in history))
        documents = [read(i) for i in sorted(history[-1][1])]
        explicit, cards = after_read((one, three, popular), titles, documents, seen, cuts)
        rows.append(dict(source=sorted(history[-1][1]), actual=sorted(targets),
                         explicit_hit=bool(explicit & targets), cards=cards))
    totals = {}
    for name in ("popular", "previous", "three"):
        offered = [r for r in rows if r["cards"][name]]
        hits = [r for r in offered if r["cards"][name]["id"] in r["actual"]]
        totals[name] = dict(offered=len(offered), misses=len(offered)-len(hits),
                            additional_hits=sum(not r["explicit_hit"] for r in hits))
    return dict(training_origins=dict(origins),
                opportunities=len(rows), explicit_hits=sum(r["explicit_hit"] for r in rows),
                totals=totals, rows=rows)
