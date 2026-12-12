"""Optional reading hints. Callers supply only verified local documents."""


def hint_fields(cards):
    if not cards:
        return {}
    return dict(previously_read_after=cards,
                reading_hint="These notes were opened after this one in past chats. "
                             "If relevant, open them to verify the details.")


def predecessors(history, targets, depth):
    used = targets.copy()
    distance = 0
    for batch in reversed(history):
        fresh = set(batch) - used
        if not fresh:
            if depth == 1:
                break
            continue
        relevance = 0.5 ** distance
        for source in sorted(fresh):
            yield source, relevance
        used.update(fresh)
        distance += 1
        if distance == depth:
            break


def reinforce(scores, targets, relevance):
    dropped = set()
    for old in list(scores):
        scores[old] *= 0.95 ** relevance
        if scores[old] < 0.05:
            dropped.add(old)
            del scores[old]
    for target in targets:
        scores[target] = scores.get(target, 0) + 0.8 * relevance / len(targets)
    return dropped


def delivered_ids(value):
    """Include nested topic, version and supplement cards already delivered."""
    if isinstance(value, dict):
        if isinstance(value.get("id"), str):
            yield value["id"]
        for item in value.values():
            yield from delivered_ids(item)
    elif isinstance(value, list):
        for item in value:
            yield from delivered_ids(item)


class PathTrial:
    def __init__(self, state, *, depth=3, minimum=2, limit=1):
        if depth not in (1, 3) or minimum not in (1, 2) or limit not in (0, 1, 2):
            raise ValueError("unsupported trial policy")
        if state.setdefault("depth", depth) != depth:
            raise ValueError("use separate state for each depth")
        self.depth, self.minimum, self.limit = depth, minimum, limit
        self.sessions = state.setdefault("sessions", {})
        self.edges = state.setdefault("edges", {})
        # One witness until a second distinct chat confirms the pair, then null.
        self.first = state.setdefault("first", {})

    def observe(self, session, result):
        """Remember delivered structured cards for dedup only, never as path exposure."""
        if not isinstance(session, str) or not session.strip():
            return
        def cards(value):
            if isinstance(value, dict):
                if isinstance(value.get("id"), str) and value.get("title"):
                    yield value["id"]
                for child in value.values():
                    yield from cards(child)
            elif isinstance(value, list):
                for child in value:
                    yield from cards(child)

        chat = self.sessions.setdefault(session, dict(recent=[], seen=[], shown=[]))
        chat["seen"] = sorted(set(chat["seen"]).union(cards(result)))

    def _learn(self, session, history, targets):
        for source, relevance in predecessors(history, targets, self.depth):
            scores = self.edges.setdefault(source, {})
            witnesses = self.first.setdefault(source, {})
            for old in reinforce(scores, targets, relevance):
                del witnesses[old]
            for target in targets:
                if witnesses.setdefault(target, session) != session:
                    witnesses[target] = None

    def complete(self, session, now, documents, titles, *, origin, offer=True, cuts=(), available=None):
        """One confirmed batch. Persist the returned exposure before sending cards.

        active learns, evaluation only displays. Unknown or mixed batches break
        the chain. Never feed the decorated tool response back as a document.
        """
        if not isinstance(session, str) or not session.strip():
            for chat in self.sessions.values():
                chat["recent"] = []
            return "unknown", []
        chat = self.sessions.setdefault(session, dict(recent=[], seen=[], shown=[]))
        targets = {doc["id"] for doc in documents}
        self.observe(session, documents)
        seen = set(chat["seen"]) | targets
        shown = set(chat["shown"])
        chat["seen"] = sorted(seen)
        if not targets or not targets <= titles.keys() or origin not in ("active", "evaluation"):
            chat["recent"] = []
            return "excluded", []
        if targets & shown:
            # The whole batch is a boundary. Do not recommend again from a click.
            chat["recent"] = []
            return "guided", []
        if origin == "active":
            history = chat["recent"] if 0 <= now - chat.get("last", now) <= 1800 else []
            self._learn(session, history, targets)
            # Older occurrences of a node cannot contribute once it appears again.
            recent = [sorted(set(batch) - targets) for batch in history]
            chat["recent"] = [b for b in recent if b] + [sorted(targets)]
            if self.depth == 1:
                chat["recent"] = chat["recent"][-1:]
            chat["last"] = now
        else:
            chat["recent"] = []
        if not offer or not self.limit:
            return origin, []
        excluded = seen | shown | set(delivered_ids(documents))
        blocked = {b for a, b in cuts if a in targets}
        scores = {}
        for source in sorted(targets):
            for key, score in self.edges.get(source, {}).items():
                if key not in titles or key in blocked or key in targets:
                    continue
                if self.minimum == 2 and self.first[source][key] is not None:
                    continue
                scores[key] = scores.get(key, 0) + score
        chosen = sorted(scores, key=lambda key: (-scores[key], key))[:self.limit]
        # Do not fill a duplicate slot with a weaker association.
        chosen = [key for key in chosen if key not in excluded]
        # Check only the finalists, before recording what the reader could see.
        if available is not None:
            chosen = [key for key in chosen if available(key)]
        chat["shown"] = sorted(shown | set(chosen))
        return origin, [dict(id=key, title=titles[key]) for key in chosen]
