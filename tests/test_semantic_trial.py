import json
from pathlib import Path

import httpx
import pytest


@pytest.fixture
def trial(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from eval_semantic import fixture
    from semantic_trial import Trial

    class Encoder:
        identity = ["test", "one"]
        calls = []
        vector = [1, 0]

        def __call__(self, texts):
            self.calls.append(texts)
            return [self.vector for _ in texts]

    with fixture(tmp_path) as service:
        yield Trial(service, tmp_path / "cache", Encoder())


def test_refresh_delete_restore_move_and_restart(trial):
    from semantic_trial import Trial
    assert trial.build()["encoded"] == 8
    assert Trial(trial.service, trial.cache, trial.client).build()["encoded"] == 0
    first = trial.search("雨", limit=2)
    second = trial.search("雨", limit=2, offset=first["next_offset"])
    assert len({h["id"] for h in first["hits"] + second["hits"]}) == 4
    assert len(trial.client.calls) == 2
    path = trial.service.writer.root / "02_Notes/reed.md"
    original = path.read_bytes()
    path.unlink()
    with pytest.raises(ValueError, match="Restart"):
        trial.search("雨", offset=2)
    assert trial.search("雨")["mode"] == "literal"
    assert trial.build()["total"] == 7
    assert "reed" not in [h["id"] for h in trial.search("雨", limit=8)["hits"]]
    path.write_bytes(original)
    assert trial.build()["encoded"] == 1
    path.rename(path.with_name("moved.md"))
    assert trial.search("雨")["mode"] == "literal"
    assert trial.build()["encoded"] == 1
    assert trial.build(rebuild=True)["encoded"] == 8
    trial.client.identity = ["test", "two"]
    assert trial.search("雨")["mode"] == "literal"
    assert trial.build()["encoded"] == 8


def test_change_during_network(trial):
    from semantic_trial import Unavailable
    trial.build()
    path = trial.service.writer.root / "02_Notes/reed.md"

    class Racing:
        identity = trial.client.identity

        def __call__(self, texts):
            with path.open("a", encoding="utf8") as f:
                f.write("changed\n")
            return [[1, 0]] * len(texts)

    trial.client = Racing()
    assert trial.search("雨")["reason"] == "changed during search"
    previous = trial.cache.read_bytes()
    with pytest.raises(Unavailable, match="建立向量索引期间原文已变化"):
        trial.build()
    assert trial.cache.read_bytes() == previous


def test_empty_low_invalid_disabled_and_relations(trial):
    trial.build()
    trial.client.vector = [-1, 0]
    empty = trial.search("无关", limit=8)
    assert empty["mode"] == "semantic" and not empty["hits"]
    trial.client.vector = [0.001, 1]
    hits = trial.search("无关", limit=8, explain=True)["hits"]
    assert all(0 < h["explanation"]["query"]["cosine"] < 0.002 for h in hits)
    assert next(h for h in hits if h["id"] == "pine")["superseded_by"][0]["id"] == "reed"
    for vector in ([1], [0, 0], [float("nan"), 1]):
        trial.client.vector = vector
        assert trial.search("芦苇通知")["mode"] == "literal"
    data = json.loads(trial.cache.read_text())
    del data["vectors"]["reed"]
    trial.cache.write_text(json.dumps(data))
    count = len(trial.client.calls)
    assert trial.search("雨")["mode"] == "literal"
    assert len(trial.client.calls) == count
    for path in (trial.service.writer.root / "02_Notes").glob("*.md"):
        path.unlink()
    trial.build()
    assert trial.search("雨")["mode"] == "semantic"
    assert len(trial.client.calls) == count
    trial.client = None
    assert trial.search("雨")["reason"] == "disabled"


def test_endpoint_order_and_redacted_failure(trial, monkeypatch):
    from semantic_trial import Endpoint
    client = Endpoint("https://example.invalid/embeddings", "model", "secret")
    trial.client = client

    def post(url, **kwargs):
        assert not kwargs["follow_redirects"]
        n = len(kwargs["json"]["input"])
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"data": [dict(index=i, embedding=[i+1, 1]) for i in reversed(range(n))]})

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(httpx.Client, "post", lambda session, url, **kw: post(
        url, follow_redirects=session.follow_redirects, **kw))
    trial.build()
    assert trial.search("雨")["hits"][0]["id"] == "elm"
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: (_ for _ in ()).throw(httpx.TimeoutException("secret")))
    result = trial.search("雨")
    assert result["mode"] == "literal" and "secret" not in str(result)
    assert "secret" not in trial.cache.read_text()


def test_clear_and_explicit_literal_pages(trial):
    trial.build()
    trial.search("雨", limit=1)
    trial.clear()
    assert not trial.cache.exists()
    with pytest.raises(ValueError, match="Restart"):
        trial.search("雨", offset=1)
    before = len(trial.client.calls)
    first = trial.search("通知", limit=1, literal=True)
    second = trial.search("通知", limit=1, offset=first["next_offset"], literal=True)
    assert first["hits"][0]["id"] != second["hits"][0]["id"]
    assert len(trial.client.calls) == before


def test_dry_run_never_contacts_endpoint(monkeypatch, capsys):
    import runpy
    import sys
    script = Path(__file__).resolve().parents[1] / "scripts/eval_semantic.py"
    monkeypatch.syspath_prepend(str(script.parent))
    monkeypatch.setattr(sys, "argv", [str(script), "https://example.invalid/embeddings", "test"])
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("unexpected request"))
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(script), run_name="__main__")
    assert stopped.value.code == 0
    assert "No request sent" in capsys.readouterr().err


@pytest.mark.parametrize("status,payload", [
    (429, {}),
    (302, {}),
    (200, {"data": [{"index": 1, "embedding": [1]}]}),
    (200, {"model": "other", "data": [{"index": 0, "embedding": [1]}]}),
    (200, []),
])
def test_http_failures_are_not_empty_results(trial, monkeypatch, status, payload):
    from semantic_trial import Endpoint
    client = Endpoint("https://example.invalid/embeddings", "test")
    trial.client.identity = client.identity
    trial.build()
    trial.client = client
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(
        status, request=httpx.Request("POST", "https://example.invalid"), json=payload))
    result = trial.search("芦苇通知")
    assert result["mode"] == "literal" and result["hits"][0]["id"] == "reed"


def test_same_fields_and_delivery_through_two_updates(trial):
    root = trial.service.writer.root
    (root / "00_Topics").mkdir(exist_ok=True)
    (root / "00_Topics/weather.md").write_text(
        "---\nid: weather\ntitle: Weather\nsummary: overview\n---\n## 近期动态\nForecast\n", encoding="utf8")
    path = root / "02_Notes/pine.md"
    path.write_text("---\nid: pine\ntitle: Pine\nkeywords: [Umbrella]\nsummary: Storage\n"
                    "topics: [weather]\nimportance: 5\n---\n## Counter\nticket\n", encoding="utf8")
    (root / "02_Notes/latest.md").write_text(
        "---\nid: latest\ntitle: Latest\nupdates: [reed]\nsummary: Moved again\n---\nWest\n", encoding="utf8")
    trial.build()
    sent = [text for batch in trial.client.calls for text in batch]
    assert any(text.split() == "Pine Umbrella Storage Counter ## Counter ticket".split() for text in sent), sent[-4:]
    assert any("Forecast" in text.split("##")[0] and "近期动态" in text.split("##")[0] for text in sent)
    options = dict(limit=1, explain=True, context_hints=["Weather"], intent="history", folder="02_Notes")
    semantic = trial.search(["Umbrella", "Ticket"], **options)
    literal = trial.search(["Umbrella", "Ticket"], literal=True, **options)
    assert trial.client.calls[-1] == ["ticket", "umbrella", "weather"]
    for result in (semantic, literal):
        hit, = result["hits"]
        assert hit["id"] == "pine" and hit["snippet"].endswith("ticket")
        assert hit["explanation"]["parts"]["exact"] == 25
        assert hit["explanation"]["parent_match"]
        assert result["supplements"][0]["id"] == "latest"
        assert hit["superseded_by"][0]["id"] == "reed"
    assert semantic["topic_overviews"] == literal["topic_overviews"]
    assert semantic["supplements"] == literal["supplements"]
    left, right = semantic["hits"][0], literal["hits"][0]
    assert left["explanation"]["factors"] == right["explanation"]["factors"]
    assert {k: v for k, v in left.items() if k not in ("score", "explanation")} == {
        k: v for k, v in right.items() if k not in ("score", "explanation")}


def test_semantic_uses_common_ranking_and_guards_page(trial):
    trial.build()
    auto = trial.search("雨", limit=8, explain=True)
    old = next(h for h in auto["hits"] if h["id"] == "pine")
    assert old["explanation"]["factors"]["evolution"] == 0.82
    assert trial.search("雨", folder="missing")["hits"] == []
    trial.search("雨", limit=1)
    trial.service.memory_read("pine")
    with pytest.raises(ValueError, match="Restart"):
        trial.search("雨", offset=1)
