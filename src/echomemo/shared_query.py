"""Federate only recall and explicit reads. Bare IDs always belong to the bound role."""


from .config import Config
from .errors import WriteError
from .shared_access import SharedAccess, has_incoming


def _origin(snapshot, owner: str, *, display_names: bool) -> dict:
    config = snapshot.config
    name = config.persona.self_name if display_names else config.profile
    return dict(source="shared", writable=False, owner=owner, owner_name=name or config.profile)


def _annotate(value, origin: dict) -> None:
    """Keep detached hits, topic cards and relation targets usable as read references.

    Scalar topic IDs and links in Markdown inherit the containing record's origin.
    """
    if isinstance(value, list):
        for item in value:
            _annotate(item, origin)
    elif isinstance(value, dict):
        for item in value.values():
            _annotate(item, origin)
        if "id" in value:
            value.update(origin)


class SharedQueries:
    """One fixed recipient. Always authorize before reading the source index."""

    def __init__(self, config: Config, library_id: str | None, live_index=None):
        self.profile = config.profile
        self.access = SharedAccess(config, library_id=library_id, live_index=live_index)

    def read(self, owner, node_id, section_idx, section, *, display_names=False, include_wikilinks=False):
        with self.access.snapshot(owner) as snapshot:
            result = snapshot.view.read(node_id, section_idx, section, include_wikilinks=include_wikilinks)
        _annotate(result, _origin(snapshot, owner, display_names=display_names))
        return result

    def _page(self, owner, selection, request, browsing, display_names):
        with self.access.snapshot(owner, selection) as snapshot:
            page = snapshot.view.browse(**request) if browsing else snapshot.view.recall(**request)
        origin = _origin(snapshot, owner, display_names=display_names)
        _annotate(page, origin)
        return page | origin | dict(status="partial" if snapshot.partial else "ok")

    def recall(self, local, scope, owner, request, *, browsing=False, display_names=False):
        """Page and rank each library independently."""
        try:
            selection = self.access.incoming()
            owners = [owner] if owner is not None else sorted(self.access.sources(selection).values())
        except WriteError:
            return local | {"shared": [{"status": "unavailable"}]}
        if not owners:
            return local if scope == "all" else local | {"shared": []}
        if request["offset"] and owner is None:
            return local | {"shared": [], "shared_paging": "Use each group's owner and next_offset."}
        groups = []
        for key in owners:
            try:
                groups.append(self._page(key, selection, request, browsing, display_names))
            except WriteError:
                groups.append({"status": "unavailable"})
        # Detached records in mixed results must identify their source.
        _annotate(local, dict(source="self", owner_name=self.profile, writable=True))
        result = local | {"shared": groups}
        return result


def offline(config: Config, result: dict) -> dict:
    """Include sharing results when configured or when availability is uncertain."""
    try:
        if not has_incoming(config):
            return result
    except WriteError:
        pass
    return result | {"shared": [{"status": "unavailable"}]}
