"""Selective relation edits use the same version, publication and undo as body edits."""

import pytest

from echomemo import history
from echomemo.config import load_config
from echomemo.errors import WriteError
from echomemo.modules import load_modules
from echomemo.relations import RELATION_FIELDS, WRITTEN_RELATIONS
from echomemo.service import EchoMemoService


@pytest.fixture
def service(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path / "dev/sample"))
    with EchoMemoService(config, load_modules(config)) as svc:
        yield svc


def create(service, key, **fields):
    return service.invoke("memory_write", dict(mode="create", node_id=key, title=key, summary=key,
                          keywords=[key], content="核对原文 " + key, **fields))


def ids(service, node, kind):
    return [row["id"] for row in service.memory_read(node)[kind]]


def test_ninth_source_preserves_order_reverse_reads_and_item_undo(service):
    for n in range(1, 10):
        create(service, f"E{n}")
    sources = ["E7", "E1", "E4", "E2", "E6", "E3", "E8", "E5"]
    note = create(service, "N", derives=sources, extends=["E2"], date="2024-03-01")
    path = service.writer.root / note["rel_path"]
    original = path.read_bytes()
    request = dict(mode="update", node_id="N", expected_hash=note["content_hash"],
                   add_relations={"derives": ["E9"]},
                   change=dict(round_id="review", item_id="sources", reason="核对依据"))
    added = service.invoke("memory_write", request)
    with service.writer.locked_documents({"N"}) as docs:
        assert list(docs["N"].derives) == [*sources, "E9"]
        assert docs["N"].date == "2024-03-01"
    assert ids(service, "E9", "derived_from") == ["N"]
    assert sorted(ids(service, "N", "derives")) == sorted([*sources, "E9"])
    with pytest.raises(WriteError) as stale:
        service.invoke("memory_write", request)
    assert stale.value.code == "conflict" and stale.value.current_hash == added["content_hash"]

    removed = service.invoke("memory_write", dict(request, expected_hash=added["content_hash"],
                             add_relations={"derives": ["E9", "E9"]}, remove_relations={"derives": ["E2", "absent"]}))
    with service.writer.locked_documents({"N"}) as docs:
        assert list(docs["N"].derives) == [key for key in sources if key != "E2"] + ["E9"]
        assert docs["N"].body == "核对原文 N"
    assert not ids(service, "E2", "derived_from")
    assert ids(service, "E2", "extended_by") == ["N"]
    tx = removed["tx_id"]
    preview = history.undo(service.writer, tx)
    assert preview["accepted"] == [tx, added["tx_id"]] and not preview["blocked"]
    assert history.undo(service.writer, tx, token=preview["token"])["ok"]
    assert path.read_bytes() == original
    assert not ids(service, "E9", "derived_from")
    assert ids(service, "E2", "derived_from") == ["N"]


def test_all_outgoing_fields_can_change_with_text_and_replacements_still_replace(service):
    create(service, "T1", folder="00_Topics")
    note = create(service, "T2", folder="00_Topics")
    changes = {kind: ["T1"] for kind in WRITTEN_RELATIONS}
    added = service.invoke("memory_write", dict(mode="append", node_id="T2", expected_hash=note["content_hash"],
                           content="继续查证", add_relations=changes))
    for kind in changes:
        assert ids(service, "T2", kind) == ["T1"]
        assert ids(service, "T1", RELATION_FIELDS[kind][1]) == ["T2"]
    replaced = service.invoke("memory_write", dict(mode="patch", node_id="T2", expected_hash=added["content_hash"],
                              old_text="继续查证", new_text="已经核实", remove_relations=changes))
    assert "已经核实" in service.memory_read("T2")["body"]
    for kind in changes:
        assert not ids(service, "T2", kind)
        assert not ids(service, "T1", RELATION_FIELDS[kind][1])
    create(service, "T3", folder="00_Topics")
    first = service.memory_write("update", node_id="T2", expected_hash=replaced["content_hash"], derives=["T1", "T3"])
    second = service.memory_write("update", node_id="T2", expected_hash=first["content_hash"], derives=["T3"])
    assert ids(service, "T2", "derives") == ["T3"]
    service.memory_write("update", node_id="T2", expected_hash=second["content_hash"], derives=[])
    assert not ids(service, "T2", "derives")


def test_repeated_ids_and_missing_edges_do_not_change_lists_or_add_empty_fields(service):
    create(service, "E")
    note = create(service, "N", derives=["E"])
    result = service.invoke("memory_write", dict(mode="update", node_id="N", expected_hash=note["content_hash"],
                            add_relations={"derives": ["E"]}, remove_relations={"extends": ["E"]}))
    assert result["content_hash"] == note["content_hash"]


def test_invalid_or_ambiguous_edits_never_commit_even_the_body(service):
    create(service, "E1")
    note = create(service, "N", derives=["E1"])
    request = dict(mode="append", node_id="N", expected_hash=note["content_hash"], content="不应写入")
    for changes, code in (
        (dict(add_relations={"derives": ["E1"]}, expected_hash=None), "expected_hash_required"),
        (dict(add_relations={"derives": ["E1"]}, derives=[]), "invalid_arguments"),
        (dict(remove_relations={"derives": ["E1"]}, add_relations={"derives": ["E1"]}), "invalid_arguments"),
        (dict(add_relations={"derived_from": ["E1"]}), "invalid_arguments"),
        (dict(add_relations={"wikilink": ["E1"]}), "invalid_arguments"),
        (dict(add_relations={"derives": service.memory_read("N")["derives"]}), "invalid_arguments"),
        (dict(add_relations={"derives": [" "]}), "invalid_arguments"),
        (dict(remove_relations={"derives": []}), "invalid_arguments"),
        (dict(add_relations={"updates": ["N"]}), "invalid_metadata"),
        (dict(add_relations={"succeeds_topic": ["E1"]}), "invalid_metadata"),
    ):
        with pytest.raises(WriteError) as error:
            service.invoke("memory_write", request | changes)
        assert error.value.code == code
    with pytest.raises(WriteError, match="add_relations"):
        create(service, "invalid", add_relations={"derives": ["E1"]})
    assert service.memory_read("N")["content_hash"] == note["content_hash"]
    assert len(history.listing(service.writer)) == 2
