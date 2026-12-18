"""One-way conversion of legacy headers, configuration and format 8 indexes."""

import re
import sqlite3

from .models import MarkdownError


def read_persona(persona: dict) -> None:
    persona.pop("glossary_heading", None)


def read_header(header) -> None:
    """Fold old names in before applying edits, so deleting a keyword sticks."""
    names = header.pop("glossary_terms", None)
    if not names:
        return
    from .tokenizer import normalize_text

    words = header.get("keywords") or []
    if isinstance(words, str):
        words = [part.strip() for part in re.split("[,，]", words) if part.strip()]
    if isinstance(names, str):
        names = [names]
    if not isinstance(words, list) or not isinstance(names, list) or not all(
        isinstance(word, str) for word in (*words, *names)
    ):
        raise MarkdownError("旧文件中的关键词必须是文本。", code="invalid_frontmatter")
    seen = {normalize_text(word) for word in words}
    merged = list(words)
    for word in names:
        key = normalize_text(word)
        if key and key not in seen:
            merged.append(word.strip())
            seen.add(key)
    if len(merged) != len(words):
        header["keywords"] = merged


def upgrade_index(db: sqlite3.Connection, target: int) -> None:
    """Run under the library lock in the same transaction as schema creation."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(nodes)")}
    if "glossary_json" in columns:
        db.execute("ALTER TABLE nodes DROP COLUMN glossary_json")
    db.execute("DELETE FROM meta_state WHERE key='parse_signature'")
    db.execute("UPDATE meta_state SET value=? WHERE key='index_format'", (str(target),))
