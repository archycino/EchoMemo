from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
import errno
import json
from multiprocessing import get_context
import os
from pathlib import Path
import shutil
import sqlite3
from threading import Barrier

import pytest

from echomemo.errors import WriteError
from echomemo.share_store import Grant, ShareStore


LIBRARY = Grant("first", "atlas", "atlas-key", "boreal", "boreal-key", "library", "")
TOPIC = replace(LIBRARY, id="topic", scope="topic", node_id="T-01")


def test_single_revoke_keeps_different_recipient_scopes_separate(tmp_path):
    store = ShareStore(tmp_path / "home", state_dir=tmp_path / "state")
    grants = [replace(TOPIC, id=name + node, recipient=name, recipient_key=name + "-key",
                      node_id=node, operation="one")
              for name in ("north", "south") for node in ("a", "b")]
    version = store.batch(grants, set(), store.read()[0])
    store.revoke("northa", version)
    remaining = {g.id: g.record for g in store.read()[1]}
    assert set(remaining) == {"northb", "southa", "southb"}
    assert remaining["northb"] != remaining["southa"] == remaining["southb"]


def test_reconfirmation_replaces_only_the_same_direction_scope_and_node(tmp_path):
    store = ShareStore(tmp_path / "home", state_dir=tmp_path / "state")
    initial, grants = store.read()
    assert grants == ()
    version = store.add(LIBRARY, initial)
    reverse = Grant("reverse", "boreal", "boreal-key", "atlas", "atlas-key", "library", "")
    version = store.add(reverse, version)
    version = store.add(TOPIC, version)
    same_node_new_identity = replace(TOPIC, id="new-topic", owner_key="new-atlas")
    replaced = store.add(same_node_new_identity, version)
    assert store.read() == (replaced, (LIBRARY, reverse, same_node_new_identity))

    with pytest.raises(WriteError) as error:
        store.revoke(same_node_new_identity.id, version)
    assert error.value.code == "conflict"
    assert error.value.details["current_version"] == replaced
    assert store.read() == (replaced, (LIBRARY, reverse, same_node_new_identity))

    revoked = store.revoke(same_node_new_identity.id, replaced)
    assert store.read() == (revoked, (LIBRARY, reverse))
    reset = store.reset(revoked)
    reset_empty = store.reset(reset)
    assert len({initial, version, replaced, revoked, reset, reset_empty}) == 6
    assert store.read() == (reset_empty, ())


def test_rejected_mutations_preserve_grants_and_version(tmp_path):
    store = ShareStore(tmp_path / "home", state_dir=tmp_path / "state")
    version = store.add(LIBRARY, store.read()[0])
    with pytest.raises(WriteError) as error:
        store.add(replace(TOPIC, id=LIBRARY.id), version)
    assert error.value.code == "conflict"
    with pytest.raises(WriteError) as error:
        store.add(replace(TOPIC, node_id=""), version)
    assert error.value.code == "invalid_arguments"
    with pytest.raises(WriteError) as error:
        store.revoke("missing", version)
    assert error.value.code == "not_found"
    assert store.read() == (version, (LIBRARY,))


def test_default_local_state_normalizes_and_separates_homes(tmp_path, monkeypatch):
    state = tmp_path / "Local State #%"
    monkeypatch.setenv("LOCALAPPDATA" if os.name == "nt" else "XDG_STATE_HOME", str(state))
    home = tmp_path / "Runtime"
    (home / "profiles").mkdir(parents=True)
    store = ShareStore(home)
    version = store.add(LIBRARY, store.read()[0])
    alias = home.with_name(home.name.upper()) if os.name == "nt" else home
    assert ShareStore(alias / "profiles" / "..").read() == (version, (LIBRARY,))
    other_version, grants = ShareStore(tmp_path / "other-home").read()
    assert other_version != version
    assert grants == ()
    assert len(list((state / "echomemo" / "sharing").glob("*/ledger.sqlite3"))) == 2
    assert list(home.iterdir()) == [home / "profiles"]

    with pytest.raises(WriteError) as error:
        ShareStore(home, state_dir=home / "state")
    assert error.value.code == "invalid_path"


def test_export_and_home_backup_do_not_restore_revoked_grant(tmp_path):
    home, state = tmp_path / "home", tmp_path / "state"
    home.mkdir()
    store = ShareStore(home, state_dir=state)
    version = store.add(LIBRARY, store.read()[0])
    export = home / "review.json"
    store.export(export)
    assert json.loads(export.read_text(encoding="utf-8")) == {
        "format": "echomemo-share-review-v1", "version": version, "grants": [asdict(LIBRARY)]
    }
    backup = tmp_path / "home-backup"
    shutil.copytree(home, backup)

    revoked = store.revoke(LIBRARY.id, version)
    with pytest.raises(WriteError) as error:
        store.export(export)
    assert error.value.code == "conflict"
    home.rename(tmp_path / "home-before-restore")
    backup.rename(home)
    assert json.loads(export.read_text(encoding="utf-8"))["grants"] == [asdict(LIBRARY)]
    assert ShareStore(home, state_dir=state).read() == (revoked, ())


def test_moving_the_entire_state_directory_aside_reopens_empty_with_a_new_version(tmp_path):
    state = tmp_path / "state"
    store = ShareStore(tmp_path / "home", state_dir=state)
    initial, _ = store.read()
    version = store.add(LIBRARY, initial)
    next(state.glob("*/ledger.sqlite3")).parent.rename(tmp_path / "old-local-state")
    new, grants = store.read()
    assert new not in {initial, version}
    assert grants == ()
    with pytest.raises(WriteError) as error:
        store.add(LIBRARY, initial)
    assert error.value.code == "conflict"
    assert store.read() == (new, ())


@pytest.mark.parametrize("corrupt", [b"", b"not SQLite", b"[]"])
def test_damaged_ledger_refuses_reads_and_changes(tmp_path, corrupt):
    state = tmp_path / "state"
    store = ShareStore(tmp_path / "home", state_dir=state)
    version = store.add(LIBRARY, store.read()[0])
    database = next(state.glob("*/ledger.sqlite3"))
    database.write_bytes(corrupt)
    with pytest.raises(WriteError) as error:
        store.read()
    assert error.value.code == "share_store_unavailable"
    with pytest.raises(WriteError) as error:
        store.reset(version)
    assert error.value.code == "share_store_unavailable"
    assert database.read_bytes() == corrupt


def test_missing_ledger_never_reinitializes_existing_state(tmp_path):
    state = tmp_path / "state"
    store = ShareStore(tmp_path / "home", state_dir=state)
    version = store.add(LIBRARY, store.read()[0])
    missing = next(state.glob("*/ledger.sqlite3"))
    missing.unlink()

    with pytest.raises(WriteError) as error:
        store.read()
    assert error.value.code == "share_store_unavailable"
    assert error.value.details["state_dir"] == str(missing.parent)
    with pytest.raises(WriteError) as error:
        store.reset(version)
    assert error.value.code == "share_store_unavailable"
    assert not missing.exists()


def test_one_ledger_ignores_retired_companion_and_preserves_settings(tmp_path):
    state = tmp_path / "state"
    home = tmp_path / "home"
    store = ShareStore(home, state_dir=state)
    version = store.add(LIBRARY, store.read()[0])
    old = next(state.glob("*/ledger.sqlite3")).with_name("anchor.sqlite3")
    assert not old.exists()
    old.write_bytes(b"retired")
    reopened = ShareStore(home, state_dir=state)
    assert reopened.read() == (version, (LIBRARY,))
    updated = reopened.revoke(LIBRARY.id, version)
    assert store.read() == (updated, ())
    assert old.read_bytes() == b"retired"


def test_failed_update_rolls_back_the_ledger(tmp_path):
    state = tmp_path / "state"
    store = ShareStore(tmp_path / "home", state_dir=state)
    version = store.add(LIBRARY, store.read()[0])
    ledger = next(state.glob("*/ledger.sqlite3"))
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("""CREATE TRIGGER simulate_failure BEFORE UPDATE ON ledger BEGIN
            SELECT RAISE(ABORT, 'simulated failure');
        END""")
    with pytest.raises(WriteError) as error:
        store.revoke(LIBRARY.id, version)
    assert error.value.code == "share_store_unavailable"
    assert store.read() == (version, (LIBRARY,))


def test_ledger_rejects_invalid_grants_and_a_database_from_another_home(tmp_path):
    state = tmp_path / "state"
    first = ShareStore(tmp_path / "home", state_dir=state)
    first.add(LIBRARY, first.read()[0])
    source = next(state.glob("*/ledger.sqlite3")).parent
    other = ShareStore(tmp_path / "other", state_dir=state)
    other.read()
    target = next(path for path in state.iterdir() if path != source)
    shutil.copyfile(source / "ledger.sqlite3", target / "ledger.sqlite3")
    with pytest.raises(WriteError) as error:
        other.read()
    assert error.value.code == "share_store_unavailable"

    invalid = json.dumps([asdict(replace(TOPIC, node_id=""))])
    with closing(sqlite3.connect(source / "ledger.sqlite3")) as db, db:
        db.execute("UPDATE ledger SET grants = ?", (invalid,))
    with pytest.raises(WriteError) as error:
        first.read()
    assert error.value.code == "share_store_unavailable"


def test_retired_grant_field_does_not_reactivate_a_ledger(tmp_path):
    state = tmp_path / "state"
    home = tmp_path / "home"
    store = ShareStore(home, state_dir=state)
    version = store.add(LIBRARY, store.read()[0])
    assert ShareStore(home, state_dir=state).read() == (version, (LIBRARY,))
    database = next(state.glob("*/ledger.sqlite3"))
    old = json.dumps([dict(asdict(LIBRARY), node_key="retired")])
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE ledger SET grants=?", (old,))
    with pytest.raises(WriteError) as error:
        store.read()
    assert error.value.code == "share_store_unavailable"
    assert error.value.details["state_dir"] == str(database.parent)
    with pytest.raises(WriteError):
        store.reset(version)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT grants FROM ledger").fetchone() == (old,)


def test_concurrent_initialization_and_compare_and_set(tmp_path):
    home, state = tmp_path / "home", tmp_path / "state"
    arrived, updating = Barrier(6, timeout=5), Barrier(6, timeout=5)

    def add_initial(grant_number):
        store = ShareStore(home, state_dir=state)
        arrived.wait()
        initial, grants = store.read()
        assert grants == ()
        updating.wait()
        grant = replace(LIBRARY, id=f"grant-{grant_number}")
        try:
            return initial, store.add(grant, initial), grant
        except WriteError as error:
            assert error.code == "conflict"
            return initial, error.details["current_version"], None

    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(add_initial, range(6)))

    assert len({initial for initial, _version, _grant in results}) == 1
    assert len({version for _initial, version, _grant in results}) == 1
    winners = [grant for _initial, _version, grant in results if grant is not None]
    assert len(winners) == 1
    assert ShareStore(home, state_dir=state).read() == (results[0][1], tuple(winners))


def _initial_read(home, state, barrier, queue):
    barrier.wait()
    queue.put(ShareStore(home, state_dir=state).read())


def test_first_initialization_is_shared_across_processes(tmp_path):
    home, state = tmp_path / "home", tmp_path / "state"
    context = get_context("spawn")
    queue, barrier = context.Queue(), context.Barrier(4, timeout=15)
    workers = [context.Process(target=_initial_read, args=(home, state, barrier, queue)) for _ in range(4)]
    try:
        for worker in workers:
            worker.start()
        snapshots = [queue.get(timeout=15) for _ in workers]
        assert snapshots == [ShareStore(home, state_dir=state).read()] * len(workers)
    finally:
        for worker in workers:
            if worker.pid is not None:
                worker.join(timeout=5)
                if worker.is_alive():
                    worker.terminate()
                    worker.join(timeout=5)
        queue.close()
    assert [worker.exitcode for worker in workers] == [0] * len(workers)
    assert len(list(state.iterdir())) == 1


@pytest.mark.parametrize("valid_winner", [True, False])
def test_initialization_reuses_access_denied_target_only_if_valid(tmp_path, monkeypatch, valid_winner):
    store = ShareStore(tmp_path / "home", state_dir=tmp_path / "state")
    rename = Path.rename

    def competing_rename(staged, target):
        if valid_winner:
            rename(staged, target)
        else:
            target.mkdir()
            (target / "ledger.sqlite3").write_bytes(b"invalid ledger")
        raise PermissionError(errno.EACCES, "simulated access denied")

    monkeypatch.setattr(Path, "rename", competing_rename)
    if valid_winner:
        version, grants = store.read()
        assert version.endswith(":0") and grants == ()
    else:
        with pytest.raises(WriteError) as unavailable:
            store.read()
        assert unavailable.value.code == "share_store_unavailable"
        assert isinstance(unavailable.value.__cause__, PermissionError)
