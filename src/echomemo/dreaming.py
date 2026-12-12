"""One live guide per library. Only the same-origin local panel edits it."""

from contextlib import closing
from hashlib import sha256
from importlib.resources import files

from .errors import WriteError


def default_text():
    return files("echomemo").joinpath("dreaming.md").read_text(encoding="utf-8")


def version(text):
    return sha256(text.encode("utf-8")).hexdigest()


def known(db, digest):
    return db.execute("SELECT 1 FROM dream_guides WHERE version=?", (digest,)).fetchone() is not None


def remember(db, text):
    db.execute("INSERT OR IGNORE INTO dream_guides(version, body) VALUES (?, ?)", (version(text), text))


def current(db, default=None):
    row = db.execute(
        "SELECT e.revision, e.use_default, g.body FROM dream_guide_edits e "
        "JOIN dream_guides g ON g.version=e.version ORDER BY e.revision DESC LIMIT 1"
    ).fetchone()
    builtin = not row or bool(row[1])
    text = (default or default_text()) if builtin else row[2]
    return dict(version=version(text), source="default" if builtin else "custom",
                revision=row[0] if row else 0, text=text)


def panel_state(db):
    default = default_text()
    history = [dict(version=v, text=t, saved_at=at) for v, t, at in db.execute(
        "SELECT version, body, saved_at FROM dream_guides ORDER BY rowid DESC")]
    return dict(skill=current(db, default), default=default, history=history)


def read(writer):
    with writer.read_snapshot() as db:
        return panel_state(db)


def save(writer, *, revision, expected_version, text):
    # Null follows the bundled guide across upgrades. A custom copy stays pinned.
    if text is not None:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if not text.strip() or "\x00" in text or len(text) > 64000:
            raise WriteError("invalid_arguments", "指南不能为空，最多 64000 字，不能包含空字符。")
    with writer.store.lock(), closing(writer.indexer.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        default = default_text()
        before = current(db, default)
        if revision != before["revision"] or expected_version != before["version"]:
            raise WriteError("conflict", "指南已在别处更改。请先复制草稿，再重新载入并比较。")
        body = default if text is None else text
        if before["text"] != body or (before["source"] == "default") != (text is None):
            remember(db, before["text"])
            remember(db, body)
            db.execute("INSERT INTO dream_guide_edits(version, use_default) VALUES (?, ?)",
                       (version(body), int(text is None)))
        return panel_state(db)
