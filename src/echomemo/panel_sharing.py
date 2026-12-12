"""Local sharing management. Preview and commit use the same scope calculation as recall."""
from collections import defaultdict
from dataclasses import replace
import sqlite3
from uuid import uuid4

from .config import profile_config_path
from .errors import IndexErrorState, WriteError
from .panel_actions import Target
from .recovery import RecoveryPending, readonly_library_database
from .share_scope import Scope, digest, future_recipient, profile_names, indexed_nodes, resolve_role, topic_children
from .share_store import Grant, ShareStore


class Batch(Target):
    public: bool = False
    recipients: list[str] = []
    library_wide: bool = False
    nodes: list[str] = []
    except_roles: list[str] = []
    except_nodes: list[str] = []
    except_topics: list[str] = []
    except_layers: list[str] = []
    except_folders: list[str] = []
    edit: str = ""
    remove: list[str] = []
    token: str = ""


_ERRORS = (OSError, ValueError, sqlite3.Error, IndexErrorState, WriteError)
_CHANGED = "角色、原文或授权已变化，请刷新后重新预览。"


def _people(home, source):
    people, unavailable = {}, []
    for name in profile_names(home):
        if name == source.config.profile:
            continue
        try:
            people[name] = resolve_role(home, name)
        except _ERRORS:
            unavailable.append(name)
    return people, unavailable


def _records(grants):
    records = defaultdict(list)
    for grant in grants:
        records[grant.record].append(grant)
    return records


def _board(service, store, source, people, unavailable):
    version, grants = store.read()
    me = source.config.profile
    own = [g for g in grants if g.owner == me]
    rows = []
    if own:
        with service.indexer.snapshot() as db:
            nodes = indexed_nodes(db)
        children = topic_children(nodes)
        for record, group in _records(own).items():
            recipients = defaultdict(list)
            for grant in group:
                recipients[grant.recipient].append(grant)
            members, warnings = set(), set()
            for name, rules in recipients.items():
                target = future_recipient(source) if name == "*" else people.get(name)
                if not target:
                    warnings.add("接收角色不可用")
                    continue
                scope = Scope(source, target, nodes, rules, children=children)
                members.update(scope.reasons)
                for issue in scope.suspended:
                    warnings.add("角色库身份已变化" if issue["reason"] == "pair_changed" else "记忆缺失或类型已变化")
            first = group[0]
            rows.append(dict(id=record, recipients=list(recipients), whole=first.scope == "library",
                             nodes=sorted({g.node_id for g in group if g.node_id}),
                             **{k: v for k, v in first.description().items() if k.startswith("except_")},
                             reason="、".join(sorted(warnings)), count=len(members),
                             members=[] if first.scope == "library" else sorted(members)))
    incoming = []
    sources = defaultdict(list)
    for grant in grants:
        if grant.addresses(me):
            sources[grant.owner].append(grant)
    for owner, received in sorted(sources.items()):
        try:
            if owner not in people:
                raise WriteError("invalid_role", "来源不可用")
            origin = people[owner]
            with readonly_library_database(origin.config.data_dir / "index.sqlite") as db:
                db.execute("BEGIN")
                nodes = indexed_nodes(db)
            children = topic_children(nodes)
            for record, group in _records(received).items():
                scope = Scope(origin, source, nodes, group, children=children)
                whole = any(g.scope == "library" for g, _ in scope.active)
                incoming.append(dict(id=record, owner=owner, owner_key=origin.key, whole=whole,
                                     count=len(scope.reasons),
                                     nodes=[] if whole else [dict(id=i, title=nodes[i].title, layer=nodes[i].layer)
                                                            for i in sorted(scope.reasons)],
                                     reason="存在暂停的授权" if scope.suspended else ""))
        except _ERRORS:
            incoming.extend(dict(id=i, owner=owner, whole=False, count=0, nodes=[], reason="来源不可用或授权已暂停")
                            for i in _records(received))
    if store.read()[0] != version:
        raise WriteError("conflict", _CHANGED)
    return dict(rows=rows, incoming=incoming, unavailable=unavailable,
                people=[dict(profile=n, name=r.config.persona.self_name, library=r.library_id)
                        for n, r in people.items()])


def _additions(q, source, people, nodes):
    if q.remove:
        return []
    if (q.public == bool(q.recipients) or q.library_wide == bool(q.nodes)
            or "*" in q.except_roles or (q.except_roles and not q.public) or set(q.except_layers) - {"L_topic", "L_detail"}):
        raise WriteError("invalid_arguments", "请选择接收角色和共享范围。")
    by_id = {r.library_id: r for r in people.values()}
    if (set(q.recipients) - by_id.keys() or set(q.nodes + q.except_nodes + q.except_topics) - nodes.keys()
            or any(nodes[i].layer != "L_topic" for i in q.except_topics)):
        raise WriteError("conflict", _CHANGED)
    targets = [future_recipient(source)] if q.public else [by_id[i] for i in sorted(set(q.recipients))]
    additions = []
    for target in targets:
        for node in sorted(set(q.nodes)) or [""]:
            scope = nodes[node].layer.removeprefix("L_") if node else "library"
            # Stable temporary IDs let confirmation reproduce the preview exactly.
            additions.append(Grant(f"new-{len(additions)}", source.config.profile, source.key,
                                   target.config.profile, target.key, scope, node,
                                   except_roles=q.except_roles, except_nodes=q.except_nodes,
                                   except_topics=q.except_topics, except_layers=q.except_layers,
                                   except_folders=q.except_folders))
    return additions


def _changes(source, people, nodes, old, additions, removed):
    affected = [g for g in old if g.id in removed] + additions
    remaining = [g for g in old if g.id not in removed]
    records = {g.id: g.record for g in remaining}
    whole = any(g.scope == "library" for g in affected)
    preview_whole = any(g.scope == "library" for g in additions)
    public = any(g.recipient == "*" for g in affected)
    audience = {**people, "*": future_recipient(source)} if public else people
    children = topic_children(nodes)
    affected_ids = {g.id for g in affected}
    # Recipients with identical applicable rules share one calculation and one result.
    groups = {}
    exposed = set()
    for name, target in audience.items():
        if not public and not any(g.addresses(name) for g in affected):
            continue
        before, kept, added = (
            [g for g in rules if g.addresses(name) and g.recipient_key in ("*", target.key)]
            for rules in (old, remaining, additions)
        )
        key = tuple(tuple(g.id for g in rules) for rules in (before, kept, added))
        if key in groups:
            groups[key]["people"].append(name)
            continue
        prior = Scope(source, target, nodes, before, children=children)
        other = Scope(source, target, nodes, kept, children=children)
        new = Scope(source, target, nodes, added, children=children)
        if not preview_whole:
            exposed.update(new.reasons)
        previous = set(prior.reasons)
        current = set(other.reasons) | set(new.reasons)
        touched = {i for g, ids in prior.active if g.id in affected_ids for i in ids}
        # Show exclusions still readable through a separate grant, even for an excluded recipient.
        for g in additions:
            if g.recipient in ("*", name):
                touched.update(new.select(g.scope, g.node_id))
        gained, lost = current - previous, previous - current
        retained = touched & other.reasons.keys()
        # Whole-library changes report totals. Only name explicit exceptions that remain visible.
        examples = retained
        if whole:
            examples = retained & {i for g in affected for i in g.except_nodes + g.except_topics}
        groups[key] = dict(people=[name], counts=[len(gained), len(lost), len(retained)],
                           gained=[] if whole else sorted(gained), lost=[] if whole else sorted(lost),
                           retained={i: sorted({records[k] for k in other.reasons[i]}) for i in sorted(examples)})
    return list(groups.values()), exposed, preview_whole


def _batch(service, store, source, people, unavailable, q):
    # Share publication must serialize with source mutations, including offline Writer calls.
    with service.writer.read_snapshot(keep_lock=True, refresh=True) as db:
        revision, _ = service.indexer.revisions(connection=db)
        version, grants = store.read()
        own = [g for g in grants if g.owner == source.config.profile]
        selected = {q.edit} if q.edit else set(q.remove)
        if (q.edit and q.remove) or selected - {g.record for g in own}:
            raise WriteError("conflict", _CHANGED)
        removed = {g.id for g in own if g.record in selected}
        nodes = indexed_nodes(db)
        additions = _additions(q, source, people, nodes)
        token = digest([version, revision, source.key, q.model_dump(exclude={"token"}),
                        [(n, r.key, r.config.persona.self_name) for n, r in people.items()]])
        if q.token:
            if token != q.token:
                raise WriteError("conflict", _CHANGED)
            operation = q.edit or uuid4().hex
            saved = [replace(g, id=uuid4().hex, operation=operation) for g in additions]
            return {"version": store.batch(saved, removed, version)}

        changes, exposed, whole = _changes(source, people, nodes, own, additions, removed)
        missing = sorted(set(unavailable) | {g.recipient for g in own if g.id in removed
                                             and g.recipient != "*" and g.recipient not in people})
        return dict(token=token, revision=revision, whole=whole, changes=changes, unavailable=missing,
                    count=len(selected) or 1,
                    texts=[dict(id=i, title=nodes[i].title, layer=nodes[i].layer, archived=nodes[i].archived,
                                topics=len(nodes[i].topics)) for i in sorted(exposed)])


def manage(service, query):
    config = service.config
    home = config.path.parent.parent.parent
    if config.environment != "profiles" or config.path != profile_config_path(home, "profiles", config.profile):
        raise WriteError("invalid_role", "仅正式环境 profiles 下的标准角色库支持共享。")
    try:
        source = resolve_role(home, config.profile)
        if source.library_id != query.library:
            raise WriteError("conflict", _CHANGED)
        store = ShareStore(home)
        people, unavailable = _people(home, source)
        if isinstance(query, Batch):
            return _batch(service, store, source, people, unavailable, query)
        return _board(service, store, source, people, unavailable)
    except RecoveryPending as error:
        raise WriteError("recovery_pending", str(error), tx_id=error.tx_id) from error
    except WriteError:
        raise
    except _ERRORS as error:
        raise WriteError("sharing_unavailable", f"无法核对共享范围。{error}") from error
