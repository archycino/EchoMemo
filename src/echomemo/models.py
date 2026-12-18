"""Shared document and section models for persistence and retrieval."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo


Layer = Literal["L_topic", "L_detail"]
PinMode = Literal["false", "pinned", "core"]


def estimate_tokens(text: str) -> int:
    """Use the workbench estimate of three UTF-8 bytes per token."""
    return (len(text.encode("utf-8")) + 2) // 3


def activity_date(
    anchor_date: str, updated_date: str, mtime_ns: int, *, today: date, timezone: ZoneInfo,
) -> date:
    """Prefer the event end date (anchor_date), then the maintenance date (updated_date).

    Only use dates up to today. If neither qualifies, use the file's modification
    date in the role's time zone, capped at today.
    """
    today_iso = today.isoformat()
    recorded = next((day for day in (anchor_date, updated_date) if day and day <= today_iso), "")
    if recorded:
        return date.fromisoformat(recorded)
    seconds = mtime_ns // 1_000_000_000
    return min(today, datetime.fromtimestamp(seconds, timezone).date())


class MarkdownError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "invalid_markdown",
        section_indices: tuple[int, ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.section_indices = section_indices


@dataclass(frozen=True, slots=True)
class Section:
    """An ATX heading and its range in the original decoded body."""

    section_idx: int
    level: int
    title: str
    start: int
    end: int
    content_start: int


@dataclass(frozen=True, slots=True)
class TopicInfo:
    """Resolved topic metadata shared by retrieval and the management views."""

    id: str
    title: str
    folder: str
    group: str
    module_type: str
    module_label: str
    status: str
    status_label: str
    pinned: PinMode
    importance: int
    summary: str
    snapshot: str
    child_count: int
    is_virtual: bool = False
    layer: Literal["L_topic"] = "L_topic"


@dataclass(frozen=True, slots=True)
class MemoryDocument:
    id: str
    rel_path: str
    title: str
    layer: Layer
    folder: str
    group: str
    module_type: str
    status: str
    pinned: PinMode
    importance: int
    date: str
    anchor_date: str
    updated: str
    summary: str
    snapshot: str
    topics: tuple[str, ...]
    keywords: tuple[str, ...]
    glossary_terms: tuple[str, ...]
    note_refs: tuple[str, ...]
    updates: tuple[str, ...]
    extends: tuple[str, ...]
    derives: tuple[str, ...]
    caused_by: tuple[str, ...]
    succeeds_topic: tuple[str, ...]
    wikilinks: tuple[str, ...]
    warnings: tuple[str, ...]
    content_hash: str
    newline: str
    body: str
    body_bytes: bytes
    sections: tuple[Section, ...]
    missing_fields: tuple[str, ...] = ()

    def read_section(self, *, section_idx: int | None = None, section: str | None = None) -> str:
        if section_idx is not None and section is not None:
            raise MarkdownError("Choose one section selector", code="invalid_section_selector")
        if section_idx is None and section is None:
            return self.body
        if section_idx is None:
            matches = tuple(heading.section_idx for heading in self.sections if heading.title == section)
            if len(matches) > 1:
                raise MarkdownError(
                    f"Section title is ambiguous: {section}",
                    code="ambiguous_section",
                    section_indices=matches,
                )
            if not matches:
                raise MarkdownError(f"Unknown section: {section}", code="section_not_found")
            section_idx = matches[0]
        if type(section_idx) is not int or not 0 <= section_idx < len(self.sections):
            raise MarkdownError("Section index is out of range", code="section_not_found")
        heading = self.sections[section_idx]
        return self.body[heading.start:heading.end]
