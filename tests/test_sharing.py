"""Local sharing policy. Every profile, ledger and backup lives in the test directory."""

from contextlib import closing
import os
import shutil
import sqlite3

import pytest

from echomemo.config import ConfigError, load_config
from echomemo.errors import WriteError
from echomemo.history import recording, undo
from echomemo.installer import create_profile
from echomemo.manage import MemoryManager
from echomemo.markdown import patch_frontmatter, render_markdown
from echomemo.modules import load_modules
from echomemo.recovery import content_hash
from echomemo.share_scope import resolve_role
from echomemo.share_store import Grant
from echomemo.service import EchoMemoService
from echomemo.shared_access import SharedAccess, has_incoming
from echomemo.sharing import Sharing
from echomemo.writer import Writer


def role(home, name, env="profiles"):
    config = load_config(create_profile(home, env, name))
    return Writer(config, modules=load_modules(config))


@pytest.fixture
def pair(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr("echomemo.share_store._default_state_dir", lambda: tmp_path / "state")
    owner = role(home, "alpha")
    role(home, "beta")
    return Sharing(home), owner


def topic(writer, name):
    return writer.write("create", summary="记录摘要", keywords=["记录词"], layer="L_topic", node_id=name, title=name, content="Topic " + name)


def detail(writer, name, *topics):
    return writer.write("create", summary="记录摘要", keywords=["记录词"], folder="02_Notes", node_id=name, title=name,
                        content="I recorded " + name, topics=list(topics))


def allow(sharing, scope, node="", owner="alpha", recipient="beta"):
    preview = sharing.preview(owner, recipient, scope, node)
    return sharing.grant(owner, recipient, scope, node, expected=preview["version"],
                         preview_token=preview["preview_token"])["grant_id"]


def visible(sharing, owner="alpha", recipient="beta"):
    return {n["id"]: set(n["grant_ids"]) for n in sharing.effective(owner, recipient)["nodes"]}


def revoke(sharing, grant):
    sharing.revoke(grant, expected=sharing.list_grants()["version"])


def journal_size(writer):
    with writer.indexer.snapshot() as db:
        return db.execute("SELECT count(*) FROM mutation_log").fetchone()[0]


def test_offline_write_checks_external_membership_before_remount(pair):
    sharing, writer = pair
    topic(writer, "shared")
    topic(writer, "hidden")
    note = detail(writer, "note", "shared")
    grant = allow(sharing, "topic", "shared")

    edited = writer.write("append", node_id=note.id, expected_hash=note.content_hash, content="Updated in place.")
    assert visible(sharing)[note.id] == {grant}
    path = writer.root / note.rel_path
    raw, stat = path.read_bytes(), path.stat()
    external = patch_frontmatter(raw, {"topics": ["hidden"]})
    assert len(external) == len(raw)
    path.write_bytes(external)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert note.id not in visible(sharing)
    with writer.indexer.snapshot() as db:
        assert db.execute("SELECT topic_id FROM node_topics WHERE child_id=?", (note.id,)).fetchone() == ("shared",)

    journal = journal_size(writer)
    with pytest.raises(WriteError, match="工作台") as error:
        writer.write("update", node_id=edited.id, expected_hash=content_hash(external), topics=["shared"])
    assert error.value.code == "share_review_required"
    assert path.read_bytes() == external
    assert journal_size(writer) == journal


def test_share_check_skips_unrelated_bodies_and_notices_external_changes(pair, monkeypatch):
    sharing, writer = pair
    shared = topic(writer, "shared")
    untouched = detail(writer, "other")
    changed = detail(writer, "changed")
    allow(sharing, "topic", shared.id)
    path = writer.root / changed.rel_path
    path.write_bytes(path.read_bytes() + b"\nNew text")
    reads = []
    read = writer.indexer._read_file

    def track(relative, previous, force_hash):
        reads.append(relative)
        return read(relative, previous, force_hash)

    monkeypatch.setattr(writer.indexer, "_read_file", track)
    writer.write("create", title="Private", summary="Private", keywords=["sample"], content="Body")
    assert changed.rel_path in reads and shared.rel_path in reads
    assert untouched.rel_path not in reads
    with pytest.raises(WriteError) as denied:
        writer.write("create", title="Public", summary="Public", keywords=["sample"], content="Body", topics=[shared.id])
    assert denied.value.code == "share_review_required"


def test_topic_exclusion_removal_checks_union_for_each_recipient(pair):
    sharing, writer = pair
    role(sharing.home, "gamma")
    topic(writer, "exclude")
    hidden = detail(writer, "hidden", "exclude")
    owner = resolve_role(sharing.home, "alpha")
    beta = resolve_role(sharing.home, "beta")
    gamma = resolve_role(sharing.home, "gamma")
    beta_rule = Grant("beta-library", "alpha", owner.key, "beta", beta.key, "library", "", except_topics=["exclude"])
    gamma_rule = Grant("gamma-library", "alpha", owner.key, "gamma", gamma.key, "library", "", except_topics=["exclude"])
    sharing.store.batch([beta_rule, gamma_rule], set(), sharing.store.read()[0])
    detail_grant = allow(sharing, "detail", "hidden")
    assert visible(sharing) == {"hidden": {detail_grant}}
    assert not visible(sharing, recipient="gamma")

    with pytest.raises(WriteError) as error:
        writer.patch_metadata(hidden.id, {"topics": []}, expected_hash=hidden.content_hash)
    assert error.value.code == "share_review_required"
    revoke(sharing, gamma_rule.id)
    writer.patch_metadata(hidden.id, {"topics": []}, expected_hash=hidden.content_hash)
    assert visible(sharing) == {"hidden": {beta_rule.id, detail_grant}}


def test_unreviewed_batch_and_merge_reject_the_entire_change(pair):
    sharing, writer = pair
    source, target = topic(writer, "source"), topic(writer, "target")
    already_visible = detail(writer, "visible", "source")
    private = detail(writer, "private", "source")
    allow(sharing, "topic", "target")
    allow(sharing, "detail", "visible")
    all_notes = (already_visible, private, source, target)
    before = {n.rel_path: (writer.root / n.rel_path).read_bytes() for n in all_notes}
    journal = journal_size(writer)

    with pytest.raises(WriteError) as error:
        writer.batch_patch_frontmatter({n.id: {"topics": ["target"]} for n in all_notes[:2]},
                                      expected_hashes={n.id: n.content_hash for n in all_notes[:2]})
    assert error.value.code == "share_review_required"
    with pytest.raises(WriteError) as error:
        MemoryManager(writer).topic_merge(source_topic=source.id, target_topic=target.id,
                                         expected_hashes={n.id: n.content_hash for n in all_notes})
    assert error.value.code == "share_review_required"
    assert journal_size(writer) == journal
    assert {key: (writer.root / key).read_bytes() for key in before} == before
    assert set(visible(sharing)) == {"target", "visible"}


def test_public_grant_checks_future_roles_and_respects_exclusions(tmp_path, monkeypatch):
    monkeypatch.setattr("echomemo.share_store._default_state_dir", lambda: tmp_path / "state")
    home = tmp_path / "home"
    writer = role(home, "alpha")
    sharing = Sharing(home)
    owner = resolve_role(home, "alpha")
    rule = Grant("public", "alpha", owner.key, "*", "*", "library", "", except_folders=["02_Notes"])
    sharing.store.add(rule, sharing.store.read()[0])
    with pytest.raises(WriteError) as error:
        topic(writer, "blocked")
    assert error.value.code == "share_review_required"
    assert detail(writer, "excluded").ok
    role(home, "beta")
    assert not visible(sharing)


def test_recreated_topic_would_reactivate_visibility_of_existing_members(pair):
    sharing, writer = pair
    drawer = topic(writer, "drawer")
    child = detail(writer, "child", "drawer")
    owner = resolve_role(sharing.home, "alpha")
    beta = resolve_role(sharing.home, "beta")
    rule = Grant("children", "alpha", owner.key, "beta", beta.key, "topic", drawer.id, except_layers=["L_topic"])
    sharing.store.add(rule, sharing.store.read()[0])
    assert visible(sharing) == {child.id: {rule.id}}
    path = writer.root / drawer.rel_path
    path.unlink()
    assert not visible(sharing)
    with pytest.raises(WriteError) as error:
        topic(writer, drawer.id)
    assert error.value.code == "share_review_required"
    assert not path.exists()


def test_temporarily_unreadable_shared_topic_cannot_gain_a_private_member(pair, tmp_path):
    sharing, writer = pair
    drawer = topic(writer, "drawer")
    private = detail(writer, "private")
    allow(sharing, "topic", drawer.id)
    alias = tmp_path / "alias.md"
    alias.hardlink_to(writer.root / drawer.rel_path)
    before = journal_size(writer)
    with pytest.raises(WriteError) as blocked:
        writer.patch_metadata(private.id, {"topics": [drawer.id]}, expected_hash=private.content_hash)
    assert blocked.value.code == "conflict" and journal_size(writer) == before
    alias.unlink()
    assert set(visible(sharing)) == {drawer.id}
    with pytest.raises(WriteError) as review:
        writer.patch_metadata(private.id, {"topics": [drawer.id]}, expected_hash=private.content_hash)
    assert review.value.code == "share_review_required"


def test_new_library_does_not_inherit_grants(pair, tmp_path):
    sharing, writer = pair
    detail(writer, "field")
    current = allow(sharing, "detail", "field")
    assert visible(sharing) == {"field": {current}}
    (sharing.home / "profiles/beta").rename(tmp_path / "previous-beta")
    role(sharing.home, "beta")
    assert not visible(sharing)


@pytest.mark.parametrize("replacement", [False, True])
def test_unavailable_recipient_allows_unrelated_changes_and_guards_returning_grant(pair, tmp_path, replacement):
    sharing, writer = pair
    drawer = topic(writer, "shared")
    private = detail(writer, "private")
    original = sharing.home / "profiles/beta"
    saved = tmp_path / "old-beta"
    grant = allow(sharing, "topic", drawer.id)
    original.rename(saved)
    if replacement:
        role(sharing.home, "beta")
        assert not visible(sharing)
    unshared = topic(writer, "unshared")
    move = writer.patch_metadata(private.id, {"topics": [unshared.id]}, expected_hash=private.content_hash)
    diary = writer.write("create", node_id="diary", title="私人日记", summary="摘要", keywords=["私人"], content="私密原文。")
    before = journal_size(writer)
    with pytest.raises(WriteError, match="撤销") as error:
        writer.patch_metadata(private.id, {"topics": [drawer.id]}, expected_hash=move.content_hash)
    assert error.value.code == "binding_unavailable" and journal_size(writer) == before
    if replacement:
        original.rename(tmp_path / "replacement-beta")
    saved.rename(original)
    assert visible(sharing) == {drawer.id: {grant}}
    assert diary.id not in visible(sharing)


@pytest.mark.parametrize("overlap", [False, True])
def test_recovery_prefix_cannot_activate_a_grant_for_a_finally_private_article(pair, overlap, monkeypatch):
    sharing, writer = pair
    from echomemo import share_changes

    with EchoMemoService(writer.config, writer.modules, shared_enabled=True) as source:
        w = source.writer
        shared = topic(w, "shared")
        private = detail(w, "temporary-member")
        trash = source.memory_manage("trash", node_id=shared.id, expected_hash=shared.content_hash, reason="整理",
                                   change=dict(round_id="r", item_id="drawer"))
        with recording("test", round_id="r", item_id="member"):
            w.patch_metadata(private.id, {"topics": [shared.id]}, expected_hash=private.content_hash)
        alpha = resolve_role(sharing.home, "alpha")
        beta = resolve_role(sharing.home, "beta")
        rule = Grant("suspended", "alpha", alpha.key, "beta", beta.key, "topic", shared.id)
        if overlap:
            independent = allow(sharing, "detail", private.id)
        sharing.store.add(rule, sharing.store.read()[0])
        recipient = SharedAccess(beta.config)
        snapshots = []
        indexed_nodes = share_changes.indexed_nodes

        def record_snapshot(db):
            snapshots.append(db)
            return indexed_nodes(db)

        monkeypatch.setattr(share_changes, "indexed_nodes", record_snapshot)
        with pytest.raises(WriteError, match="分步恢复"):
            undo(w, trash["tx_id"], whole=True)
        assert len(snapshots) == 1
        if overlap:
            assert visible(sharing) == {private.id: {independent}}
            revoke(sharing, independent)
        assert not visible(sharing)
        with pytest.raises(WriteError):
            with recipient.snapshot(alpha.key):
                pytest.fail("The suspended grant must not open a shared snapshot")


@pytest.mark.parametrize("conflict", [False, True])
def test_pending_undo_keeps_shared_views_closed_until_safe_publication(pair, conflict):
    sharing, writer = pair
    with EchoMemoService(writer.config, writer.modules, shared_enabled=True) as source:
        w = source.writer
        published = detail(w, "published")
        private = detail(w, "private")
        rule = allow(sharing, "detail", published.id)
        trash = source.memory_manage("trash", node_id=published.id, expected_hash=published.content_hash, reason="整理",
                                   change=dict(round_id="r", item_id="one"))
        with recording("test", round_id="r", item_id="one"):
            changed = w.write("append", node_id=private.id, expected_hash=private.content_hash, content="临时正文。")
        alpha = resolve_role(sharing.home, "alpha")
        beta = resolve_role(sharing.home, "beta")
        recipient = SharedAccess(beta.config)
        plan = undo(w, trash["tx_id"], whole=True)
        assert [(e["id"], e["effect"]) for e in plan["effects"]] == [(published.id, "新增可读")]

        def interrupt(phase, *_):
            if phase == "file_replaced":
                raise KeyboardInterrupt

        w.store.checkpoint = interrupt
        try:
            with pytest.raises(KeyboardInterrupt):
                undo(w, trash["tx_id"], whole=True, token=plan["token"], request_id="retry")
        finally:
            w.store.checkpoint = None
        assert (w.root / published.rel_path).exists()
        assert content_hash((w.root / private.rel_path).read_bytes()) == changed.content_hash
        with pytest.raises(WriteError):
            with recipient.snapshot(alpha.key):
                pytest.fail("The interrupted journal must not yield a shared snapshot")
        if conflict:
            path = w.root / private.rel_path
            external = path.read_bytes() + "外部保存。".encode()
            path.write_bytes(external)
            with pytest.raises(WriteError) as conflict_error:
                undo(w, trash["tx_id"], whole=True, token=plan["token"], request_id="retry")
            assert conflict_error.value.code == "conflict" and path.read_bytes() == external
        else:
            undo(w, trash["tx_id"], whole=True, token=plan["token"], request_id="retry")
        assert visible(sharing) == {published.id: {rule}}
        with recipient.snapshot(alpha.key) as snap:
            assert snap.ids == {published.id}


def test_direction_overlap_and_live_external_membership(pair):
    sharing, writer = pair
    topic(writer, "north")
    topic(writer, "south")
    item = detail(writer, "field", "north", "south")
    detail(writer, "private", "south")
    assert not visible(sharing)
    preview = sharing.preview("alpha", "beta", "detail", "field")
    assert len(preview["nodes"]) == 1 and "I recorded field" in preview["nodes"][0]["markdown"]
    one = allow(sharing, "detail", "field")
    drawer = allow(sharing, "topic", "north")
    assert visible(sharing) == {"north": {drawer}, "field": {one, drawer}}
    effects = {g["id"]: g for g in sharing.effective("alpha", "beta")["grants"]}
    assert effects[drawer]["loses_if_revoked"] == ["north"]
    assert effects[drawer]["retained_if_revoked"] == ["field"]
    assert not visible(sharing, "beta", "alpha")
    path = writer.root / item.rel_path
    new = render_markdown({"id": "new", "title": "new", "topics": ["north"]}, "I recorded new")
    path.with_name("new.md").write_bytes(new)
    path.write_bytes(patch_frontmatter(path.read_bytes(), {"topics": ["south"]}))
    assert visible(sharing) == {"north": {drawer}, "field": {one}, "new": {drawer}}
    revoke(sharing, one)
    assert "field" not in visible(sharing)
    path.write_bytes(patch_frontmatter(path.read_bytes(), {"topics": ["north"]}))
    assert visible(sharing)["field"] == {drawer}
    revoke(sharing, drawer)
    assert not visible(sharing)


def test_whole_library_tracks_future_nodes_without_transitive_grants(pair):
    sharing, writer = pair
    role(sharing.home, "gamma")
    all_nodes = allow(sharing, "library")
    allow(sharing, "library", owner="beta", recipient="gamma")
    later = render_markdown({"id": "later", "title": "later"}, "Topic later")
    (writer.root / "00_Topics" / "later.md").write_bytes(later)
    assert visible(sharing) == {"later": {all_nodes}}
    assert not visible(sharing, "beta", "gamma")
    assert not visible(sharing, "alpha", "gamma")
    allow(sharing, "library", owner="beta", recipient="alpha")
    revoke(sharing, all_nodes)
    assert len(sharing.list_grants()["grants"]) == 2


def test_stale_review_and_external_save_preserves_grant(pair):
    sharing, writer = pair
    item = detail(writer, "field")
    path = writer.root / item.rel_path
    preview = sharing.preview("alpha", "beta", "detail", "field")
    path.write_bytes(path.read_bytes() + b"\nChanged privately\n")
    with pytest.raises(WriteError, match="stale"):
        sharing.grant("alpha", "beta", "detail", "field", expected=preview["version"],
                      preview_token=preview["preview_token"])
    old = allow(sharing, "detail", "field")
    replacement = path.with_suffix(".tmp")
    replacement.write_bytes(path.read_bytes() + b"\nEditor save\n")
    replacement.replace(path)
    assert visible(sharing) == {"field": {old}}
    new = allow(sharing, "detail", "field")
    assert visible(sharing) == {"field": {new}}
    assert len(sharing.list_grants()["grants"]) == 1
    raw = path.read_bytes()
    path.unlink()
    path.write_bytes(raw)
    assert visible(sharing)


def test_merge_keeps_source_grant_and_independent_detail_only(pair):
    sharing, writer = pair
    a, b = topic(writer, "north"), topic(writer, "south")
    child = detail(writer, "field", "north")
    drawer = allow(sharing, "topic", "north")
    one = allow(sharing, "detail", "field")
    MemoryManager(writer).topic_merge(source_topic=a.id, target_topic=b.id,
        expected_hashes={n.id: n.content_hash for n in (a, b, child)})
    assert visible(sharing) == {"north": {drawer}, "field": {one}}
    writer.rebuild()
    assert visible(sharing) == {"north": {drawer}, "field": {one}}


def test_restore_cannot_reinstate_revoked_access_and_same_library_keeps_pair(pair, tmp_path):
    sharing, writer = pair
    detail(writer, "field")
    grant = allow(sharing, "library")
    source = writer.root.parent
    backup = tmp_path / "backup"
    shutil.copytree(source, backup)
    sharing.export(tmp_path / "settings.json")
    revoke(sharing, grant)
    source.rename(tmp_path / "retired")
    shutil.copytree(backup, source)
    assert not visible(sharing)
    second = allow(sharing, "library")
    recipient = sharing.home / "profiles/beta"
    recipient.rename(tmp_path / "old-beta")
    shutil.copytree(tmp_path / "old-beta", recipient)
    assert visible(sharing) == {"field": {second}}
    recipient.rename(tmp_path / "unavailable")
    revoke(sharing, second)
    assert sharing.list_grants()["grants"] == []


def test_rejects_invalid_scope_ambiguous_source_and_unfinished_writes(pair):
    sharing, writer = pair
    item = detail(writer, "field")
    with pytest.raises(WriteError):
        allow(sharing, "topic", "field")
    with pytest.raises(WriteError):
        allow(sharing, "library", owner="alpha", recipient="alpha")
    with pytest.raises(ConfigError):
        allow(sharing, "library", recipient="../demo/beta")
    path = writer.root / item.rel_path
    duplicate = path.with_name("duplicate.md")
    duplicate.write_bytes(path.read_bytes())
    with pytest.raises(WriteError, match="duplicate"):
        allow(sharing, "library")
    duplicate.unlink()
    with sqlite3.connect(writer.root.parent / ".data/index.sqlite") as db:
        db.execute("INSERT INTO mutation_log VALUES ('pending', 'prepared', '{}')")
    db.close()
    with pytest.raises(WriteError, match="Recover"):
        allow(sharing, "library")
    assert not sharing.list_grants()["grants"]


def test_two_drawers_one_memory_and_four_independent_grants(pair):
    sharing, writer = pair
    topic(writer, "work")
    topic(writer, "study")
    detail(writer, "lesson", "work", "study")
    work = allow(sharing, "topic", "work")
    study = allow(sharing, "topic", "study")
    one = allow(sharing, "detail", "lesson")
    whole = allow(sharing, "library")
    assert visible(sharing)["lesson"] == {work, study, one, whole}
    revoke(sharing, whole)
    revoke(sharing, one)
    revoke(sharing, work)
    assert visible(sharing) == {"study": {study}, "lesson": {study}}
    revoke(sharing, study)
    assert visible(sharing) == {}


def test_new_child_invalidates_unconfirmed_preview_and_rebuilt_drawer_keeps_id(pair):
    sharing, writer = pair
    drawer = topic(writer, "work")
    preview = sharing.preview("alpha", "beta", "topic", "work")
    detail(writer, "lesson", "work")
    with pytest.raises(WriteError, match="stale"):
        sharing.grant("alpha", "beta", "topic", "work", expected=preview["version"],
                      preview_token=preview["preview_token"])
    allow(sharing, "topic", "work")
    path = writer.root / drawer.rel_path
    raw = path.read_bytes()
    path.unlink()
    path.write_bytes(raw)
    assert visible(sharing)


def test_same_library_retains_grants_but_moved_home_has_separate_settings(pair, tmp_path):
    sharing, writer = pair
    detail(writer, "lesson")
    allow(sharing, "library")
    source = writer.root.parent
    source.rename(tmp_path / "original")
    shutil.copytree(tmp_path / "original", source)
    assert visible(sharing)
    allow(sharing, "library")
    moved = tmp_path / "moved"
    sharing.home.rename(moved)
    other = Sharing(moved, state_dir=tmp_path / "state")
    assert not visible(other)


@pytest.mark.parametrize("env", ["dev", "demo"])
def test_non_production_profiles_cannot_be_selected_as_recipients(pair, env):
    sharing, _ = pair
    role(sharing.home, "other", env)
    with pytest.raises(ConfigError):
        allow(sharing, "library", recipient="other")
    assert not sharing.list_grants()["grants"]


def test_unshared_pair_does_not_open_text_and_mid_review_edit_is_rejected(pair, monkeypatch):
    from echomemo import share_scope

    sharing, writer = pair
    item = detail(writer, "field")
    path = writer.root / item.rel_path
    original = share_scope._read_file
    calls = []

    def edit_after_read(selected):
        result = original(selected)
        calls.append(selected)
        if len(calls) == 1:
            path.write_bytes(path.read_bytes() + b"\nLate change\n")
        return result

    monkeypatch.setattr(share_scope, "_read_file", edit_after_read)
    assert not visible(sharing)
    assert not calls
    preview = sharing.preview("alpha", "beta", "detail", "field")
    with pytest.raises(WriteError, match="stale"):
        sharing.grant("alpha", "beta", "detail", "field", expected=preview["version"],
                      preview_token=preview["preview_token"])


def inspect_scope(access, owner):
    with access.snapshot(owner) as snapshot:
        return snapshot


def test_runtime_without_direct_grants_has_no_side_effects(pair, tmp_path):
    sharing, owner = pair
    recipient = load_config(sharing.home / "profiles/beta/config.toml")
    state = tmp_path / "state"
    access = SharedAccess(recipient, state_dir=state)
    assert access.sources() == {} and not has_incoming(recipient, state_dir=state)
    with pytest.raises(WriteError) as error:
        inspect_scope(access, "unknown")
    assert error.value.code == "shared_unavailable"
    assert not state.exists()

    role(sharing.home, "gamma")
    allow(sharing, "library")
    allow(sharing, "library", owner="beta", recipient="gamma")
    gamma = SharedAccess(load_config(sharing.home / "profiles/gamma/config.toml"), state_dir=state)
    assert set(gamma.sources()) == {"beta"}
    demo = SharedAccess(role(sharing.home, "beta", env="demo").config, state_dir=state)
    assert demo.sources() == {}
    assert SharedAccess(owner.config, state_dir=state).sources() == {}


def test_runtime_reauthorizes_queued_reads_after_revocation_and_write(pair, monkeypatch):
    from echomemo.recovery import library_lock

    sharing, writer = pair
    existing = detail(writer, "existing")
    retained = allow(sharing, "detail", existing.id)
    revoked = allow(sharing, "library")
    access = SharedAccess(load_config(sharing.home / "profiles/beta/config.toml"))
    before = access.incoming()
    owner_id = access.sources(before)["alpha"]
    revoke(sharing, revoked)
    private = detail(writer, "private")
    assert private.ok

    incoming = access.incoming

    def check_lock():
        with pytest.raises(TimeoutError):
            with library_lock(writer.root, timeout=0, existing=True):
                pass
        return incoming()

    monkeypatch.setattr(access, "incoming", check_lock)
    with pytest.raises(WriteError) as error:
        with access.snapshot(owner_id, before) as snapshot:
            assert snapshot.ids == {existing.id}
            snapshot.view.read(private.id)
    assert error.value.code == "shared_unavailable"
    revoke(sharing, retained)
    with pytest.raises(WriteError, match="Shared reference unavailable"):
        with access.snapshot(owner_id, before):
            pytest.fail("Revoked grants reached the current source snapshot")


def test_cli_grant_publishes_reviewed_text_before_live_read(pair):
    sharing, writer = pair
    item = detail(writer, "field")
    path = writer.root / item.rel_path
    stamp = path.stat()
    path.write_bytes(path.read_bytes().replace(b"I recorded field", b"A shared excerpt"))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    with writer.indexer.snapshot() as db:
        assert db.execute("SELECT body_markdown FROM nodes WHERE node_id=?", (item.id,)).fetchone()[0] == "I recorded field"

    args = ("alpha", "beta", "detail", item.id)
    preview = sharing.preview(*args)
    assert "A shared excerpt" in preview["nodes"][0]["markdown"]
    sharing.grant(*args, expected=preview["version"], preview_token=preview["preview_token"])
    recipient = load_config(sharing.home / "profiles/beta/config.toml")
    access = SharedAccess(recipient, live_index=lambda _: writer.indexer)
    with access.snapshot(access.sources()["alpha"]) as snapshot:
        assert snapshot.view.read(item.id)["body"] == "A shared excerpt"


def test_runtime_refreshes_only_changed_files_and_rechecks_membership_and_revocation(pair, tmp_path, monkeypatch):
    from echomemo import indexer

    sharing, writer = pair
    drawer = topic(writer, "shared")
    child = detail(writer, "child", "shared")
    private = detail(writer, "private")
    drawer_grant = allow(sharing, "topic", "shared")
    recipient = load_config(sharing.home / "profiles/beta/config.toml")
    access = SharedAccess(recipient, state_dir=tmp_path / "state")
    assert has_incoming(recipient, state_dir=tmp_path / "state")
    owner_id = access.sources()["alpha"]
    snapshot = inspect_scope(access, owner_id)
    assert snapshot.config == writer.config
    assert not snapshot.partial
    assert snapshot.ids == {drawer.id, child.id}

    parsed = []
    parse = indexer.parse_markdown

    def track_parse(raw, path, *args, **kwargs):
        parsed.append(path)
        return parse(raw, path, *args, **kwargs)

    monkeypatch.setattr(indexer, "parse_markdown", track_parse)
    assert inspect_scope(access, owner_id).ids == snapshot.ids
    assert parsed == []
    private_path = writer.root / private.rel_path
    private_path.write_bytes(private_path.read_bytes() + b"\nAn unshared edit\n")
    assert inspect_scope(access, owner_id).ids == snapshot.ids
    assert parsed == [private.rel_path]
    child_path = writer.root / child.rel_path
    child_path.write_bytes(patch_frontmatter(child_path.read_bytes(), {"topics": []}))
    assert inspect_scope(access, owner_id).ids == {drawer.id}
    revoke(sharing, drawer_grant)
    with pytest.raises(WriteError, match="Shared reference unavailable"):
        inspect_scope(access, owner_id)
    assert access.sources() == {}


def test_runtime_partial_and_unavailable_disclose_no_private_state(pair, tmp_path):
    sharing, writer = pair
    broken = detail(writer, "private-suspension")
    valid = detail(writer, "valid")
    allow(sharing, "detail", broken.id)
    valid_grant = allow(sharing, "detail", valid.id)
    broken_path = writer.root / broken.rel_path
    broken_path.unlink()
    access = SharedAccess(load_config(sharing.home / "profiles/beta/config.toml"), state_dir=tmp_path / "state")
    owner_id = access.sources()["alpha"]
    snapshot = inspect_scope(access, owner_id)
    assert snapshot.partial and snapshot.ids == {valid.id}
    revoke(sharing, valid_grant)
    with pytest.raises(WriteError) as error:
        inspect_scope(access, owner_id)
    assert error.value.as_dict() == {
        "ok": False, "code": "shared_unavailable",
        "message": "Shared reference unavailable. Search again before reading.",
    }


def test_runtime_source_reads_preserve_cold_library_data(pair, tmp_path):
    sharing, writer = pair
    detail(writer, "item")
    allow(sharing, "library")
    with closing(sqlite3.connect(writer.config.data_dir / "index.sqlite")) as db:
        db.execute("SELECT * FROM meta_state").fetchall()
    assert not (writer.config.data_dir / "index.sqlite-wal").exists()
    root = writer.root.parent

    def files():
        # SQLite may create coordination files even with mode=ro. No committed
        # pages may be appended to the initially empty write-ahead log.
        wal = writer.config.data_dir / "index.sqlite-wal"
        assert not wal.exists() or wal.stat().st_size == 0
        sidecars = {wal, writer.config.data_dir / "index.sqlite-shm"}
        return {item.relative_to(root): item.read_bytes() for item in root.rglob("*")
                if item.is_file() and item not in sidecars}

    before = files()
    access = SharedAccess(load_config(sharing.home / "profiles/beta/config.toml"), state_dir=tmp_path / "state")
    owner_id = access.sources()["alpha"]
    snapshot = inspect_scope(access, owner_id)
    assert inspect_scope(access, owner_id).ids == snapshot.ids
    assert files() == before
    lock = root / ".echomemo.lock"
    lock.unlink()
    with pytest.raises(WriteError, match="Shared reference unavailable"):
        inspect_scope(access, owner_id)
    assert not lock.exists()


def test_source_recovers_after_external_duplicate_is_removed(pair, tmp_path):
    sharing, writer = pair
    item = detail(writer, "field")
    allow(sharing, "library")
    access = SharedAccess(load_config(sharing.home / "profiles/beta/config.toml"), state_dir=tmp_path / "state")
    owner = access.sources()["alpha"]
    path = writer.root / item.rel_path
    duplicate = path.with_name("zzz-duplicate.md")
    duplicate.write_bytes(path.read_bytes())
    with pytest.raises(WriteError, match="Shared reference unavailable"):
        inspect_scope(access, owner)
    duplicate.unlink()
    assert inspect_scope(access, owner).ids == {"field"}


def test_public_exceptions_follow_membership_and_preserve_other_grants(pair, tmp_path):
    sharing, writer = pair
    topic(writer, "open")
    topic(writer, "private")
    detail(writer, "both", "open", "private")
    detail(writer, "allowed", "open")
    detail(writer, "hidden", "open")
    writer.write("create", summary="记录摘要", keywords=["记录词"], folder="03_Journal", node_id="journal", title="Journal", content="private")
    owner = resolve_role(sharing.home, "alpha")
    rule = Grant("public", "alpha", owner.key, "*", "*", "library", "",
                 except_roles=["beta"], except_nodes=["hidden"], except_topics=["private"],
                 except_layers=["L_topic"], except_folders=["03_Journal"])
    sharing.store.add(rule, sharing.store.read()[0])
    assert not visible(sharing)
    future = role(sharing.home, "gamma")
    access = SharedAccess(future.config, state_dir=tmp_path / "state")
    assert inspect_scope(access, owner.key).ids == {"allowed"}
    detail(writer, "later", "private")
    assert inspect_scope(access, owner.key).ids == {"allowed"}
    extra = allow(sharing, "detail", "both", recipient="gamma")
    assert visible(sharing, "alpha", "gamma") == {"allowed": {"public"}, "both": {extra}}
    assert inspect_scope(access, owner.key).ids == {"allowed", "both"}
    revoke(sharing, extra)
    assert inspect_scope(access, owner.key).ids == {"allowed"}
    revoke(sharing, "public")
    assert not access.sources()


def test_trash_uses_current_grants_and_rechecks_preview(pair, monkeypatch):
    sharing, writer = pair
    manager = MemoryManager(writer)
    parent = topic(writer, "north")
    n = detail(writer, "field", "north")
    direct = allow(sharing, "detail", "field")
    from echomemo.service import EchoMemoService

    recipient = load_config(sharing.home / "profiles/beta/config.toml")
    local = Writer(recipient).write("create", node_id="field", title="同号", summary="本库",
                                    keywords=["本库"], content="只在乙库")
    owner = SharedAccess(recipient).sources()["alpha"]

    def check_recipient(allowed):
        with EchoMemoService(recipient, load_modules(recipient), shared_enabled=True) as service:
            assert service.memory_read("field")["content_hash"] == local.content_hash
            results = service.memory_recall(queries=["field"], scope="shared", owner=owner)
            hits = [hit["id"] for group in results["shared"] for hit in group.get("hits", [])]
            assert ("field" in hits) == allowed
            if allowed:
                assert service.memory_read("field", owner=owner)["content_hash"] == n.content_hash
            else:
                with pytest.raises(WriteError):
                    service.memory_read("field", owner=owner)

    check_recipient(True)
    with pytest.raises(WriteError, match="挂载"):
        manager.trash(node_id="north", expected_hash=parent.content_hash, reason="非空")
    from unittest.mock import Mock

    with monkeypatch.context() as patch:
        reconcile = Mock(wraps=writer.indexer.reconcile)
        patch.setattr(writer.indexer, "reconcile", reconcile)
        moved = manager.trash(node_id="field", expected_hash=n.content_hash, reason="重复")
        # Check membership and sharing in one full scan. Publication updates just the changed path.
        assert sum(not call.args and call.kwargs.get("force_hash") for call in reconcile.call_args_list) == 1
    assert not visible(sharing)
    check_recipient(False)
    revoke(sharing, direct)
    args = dict(entry_id=moved["entry_id"], expected_hash=n.content_hash)
    preview = manager.change_trash("trash_restore", panel=True, **args)
    assert not preview["effects"]
    grant = allow(sharing, "library")
    with pytest.raises(WriteError, match="重新预览"):
        manager.change_trash("trash_restore", panel=True, token=preview["token"], **args)
    with pytest.raises(WriteError) as error:
        manager.trash_restore(**args)
    assert error.value.code == "share_review_required"
    preview = manager.change_trash("trash_restore", panel=True, **args)
    assert preview["effects"][0]["recipient"] == "beta"
    manager.change_trash("trash_restore", panel=True, token=preview["token"], **args)
    assert visible(sharing)["field"] == {grant}
    check_recipient(True)
    revoke(sharing, grant)
    assert not visible(sharing)
    check_recipient(False)

def test_undo_rechecks_current_audience(pair):
    from echomemo.history import undo
    sharing, w = pair
    note = detail(w, "note")
    edit = w.write("append", node_id=note.id, expected_hash=note.content_hash, content="later")
    plan = undo(w, edit.tx_id)
    allow(sharing, "detail", note.id)
    with pytest.raises(WriteError, match="重新预览"):
        undo(w, edit.tx_id, token=plan["token"])
    assert any(e["recipient"] == "beta" and e["effect"] == "仍可读"
               for e in undo(w, edit.tx_id)["effects"])


def test_first_index_initializes_sharing_before_any_writer_opens(tmp_path, monkeypatch):
    from echomemo.indexer import Indexer

    home = tmp_path / "home"
    monkeypatch.setattr("echomemo.share_store._default_state_dir", lambda: tmp_path / "state")
    for name in ("alpha", "beta"):
        config = load_config(create_profile(home, "profiles", name))
        Indexer(config, load_modules(config))
    sharing = Sharing(home)
    grant = allow(sharing, "library")
    assert visible(sharing) == {}
    revoke(sharing, grant)
