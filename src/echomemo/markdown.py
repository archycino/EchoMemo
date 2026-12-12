"""Parse and serialize Markdown memory files without filesystem side effects."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from io import StringIO
from pathlib import Path, PurePosixPath
import posixpath
import re
import unicodedata

from ruamel.yaml import YAML
from ruamel.yaml.constructor import RoundTripConstructor
from ruamel.yaml.error import YAMLError

from .config import FolderPolicy, default_folder_policy, folder_layer, is_valid_memory_path
from .models import MarkdownError, MemoryDocument, PinMode, Section
from .modules import LIFECYCLE_STATUSES, ModuleRegistry


_BOM = b"\xef\xbb\xbf"
_NEWLINE = re.compile(r"\r\n|\r|\n")
_BYTE_NEWLINE = re.compile(rb"\r\n|\r|\n")
_HEADER_OPEN = re.compile(rb"---[ \t]*(?:\r\n|\r|\n)")
_HEADER_CLOSE = re.compile(rb"(?<![^\r\n])---[ \t]*(?:\r\n|\r|\n|\Z)")
_ATX = re.compile(r"^ {0,3}(#{1,6})(?=[ \t]|$)[ \t]*(.*)$")
_FENCE = re.compile(r"^ {0,3}([`]{3,}|~{3,})(.*)$")
_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`)(.*?)(?<!`)\1(?!`)")
_WIKILINK = re.compile(r"(?<![!\\])\[\[([^\[\]]+)\]\]")
_OBSIDIAN = r"(?<![A-Za-z0-9_])(?i:Obsidian)\s*[:：]"
_LINK_OR_OBSIDIAN = re.compile(rf"{_WIKILINK.pattern}|{_OBSIDIAN}")
_LINK_LIST_SEPARATOR = re.compile(r"\s*(?:[,，、]\s*)?")
_STAR_EMPHASIS = re.compile(r"(?<![\\*])(\*{1,3})(?![\s*])(.+?)(?<![\s\\*])\1(?!\*)")
_UNDERSCORE_EMPHASIS = re.compile(r"(?<![\\\w])(_{1,3})(?![\s_])(.+?)(?<![\s\\_])\1(?!\w)")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}[\s_-]+")
_LIST_MARKER = re.compile(r"^(?:[-+*]|\d+[.)])[ \t]+")
_THEMATIC_BREAK = re.compile(r"^(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")


@dataclass(frozen=True, slots=True)
class _Parts:
    opening: bytes
    yaml: bytes
    closing: bytes
    body: bytes

    @property
    def header(self) -> bytes:
        return self.opening + self.yaml + self.closing

    @property
    def newline(self) -> str:
        return _line_ending(self.body, _line_ending(self.opening))


def _line_ending(raw: bytes, default: str = "\n") -> str:
    match = _BYTE_NEWLINE.search(raw)
    return match[0].decode("ascii") if match else default


def _split(raw: bytes) -> _Parts:
    start = len(_BOM) if raw.startswith(_BOM) else 0
    opening = _HEADER_OPEN.match(raw, start)
    if not opening:
        return _Parts(raw[:start], b"", b"", raw[start:])
    closing = _HEADER_CLOSE.search(raw, opening.end())
    if not closing:
        raise MarkdownError("Frontmatter is missing its closing delimiter", code="invalid_frontmatter")
    return _Parts(raw[:opening.end()], raw[opening.end():closing.start()], closing[0], raw[closing.end():])


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise MarkdownError("Memory files must be UTF-8", code="invalid_encoding") from error


class _MemoryYamlConstructor(RoundTripConstructor):
    def construct_yaml_timestamp(self, node):
        try:
            return super().construct_yaml_timestamp(node)
        except ValueError:
            # 保留无效日期的原值，供索引诊断和后续修正。
            return self.construct_scalar(node)


_MemoryYamlConstructor.add_constructor("tag:yaml.org,2002:timestamp", _MemoryYamlConstructor.construct_yaml_timestamp)


def _yaml() -> YAML:
    yaml = YAML(typ="rt")
    yaml.Constructor = _MemoryYamlConstructor
    yaml.preserve_quotes = True
    yaml.width = 10_000
    return yaml


def _load_metadata(raw: bytes) -> Mapping:
    try:
        metadata = _yaml().load(_decode(raw))
    except YAMLError as error:
        raise MarkdownError(f"Invalid YAML frontmatter: {error}", code="invalid_frontmatter") from error
    if metadata is None:
        return {}
    if not isinstance(metadata, Mapping):
        raise MarkdownError("Frontmatter must be a YAML mapping", code="invalid_frontmatter")
    return metadata


def _dump_metadata(metadata: Mapping, newline: str) -> bytes:
    if newline not in ("\n", "\r\n", "\r"):
        raise MarkdownError("Unsupported newline sequence")
    stream = StringIO()
    try:
        if metadata or getattr(metadata, "ca", None):
            _yaml().dump(metadata, stream)
    except YAMLError as error:
        raise MarkdownError(f"Cannot serialize frontmatter: {error}", code="invalid_frontmatter") from error
    return _NEWLINE.sub(newline, stream.getvalue()).encode("utf-8")


def normalize_pin_mode(value: object) -> PinMode | None:
    """Convert YAML Boolean and string values to the internal three modes."""
    text = _text(value)
    if value is False or text == "false":
        return "false"
    if text == "pinned":
        return "pinned"
    if text == "core":
        return "core"
    return None


def _canonicalize_metadata(metadata) -> None:
    if "pinned" in metadata and (mode := normalize_pin_mode(metadata["pinned"])) is not None:
        metadata["pinned"] = False if mode == "false" else mode


def render_markdown(
    metadata: Mapping[str, object], body: str, *, newline: str = "\n",
) -> bytes:
    """Render a new file with a conventional frontmatter boundary."""
    canonical = dict(metadata)
    _canonicalize_metadata(canonical)
    yaml = _dump_metadata(canonical, newline)
    delimiter = f"---{newline}".encode("ascii")
    return delimiter + yaml + delimiter + _NEWLINE.sub(newline, body).encode("utf-8")


def patch_frontmatter(raw: bytes, updates: Mapping[str, object]) -> bytes:
    """Update YAML while preserving the delimiters, BOM and all body bytes."""
    parts = _split(raw)
    metadata = _load_metadata(parts.yaml)
    original = dict(metadata)
    comments = parts.yaml if not metadata and all(
        not line.strip() or line.lstrip().startswith(b"#") for line in parts.yaml.splitlines()
    ) else b""
    metadata.update(updates)
    _canonicalize_metadata(metadata)
    if metadata == original and all(
        isinstance(value, bool) == isinstance(original[key], bool) for key, value in metadata.items()
    ):
        return raw
    if not parts.closing:
        delimiter = f"---{parts.newline}".encode("ascii")
        return parts.opening + delimiter + _dump_metadata(metadata, parts.newline) + delimiter + parts.body
    updated = _dump_metadata(metadata, _line_ending(parts.opening))
    return parts.opening + comments + updated + parts.closing + parts.body


def _with_body(parts: _Parts, body: bytes) -> bytes:
    header = parts.header
    if parts.closing and body and not parts.closing.endswith((b"\r", b"\n")):
        header += parts.newline.encode("ascii")
    return header + body


def original_body(raw: bytes) -> str:
    """Display an archived document without interpreting its historical metadata."""
    return _decode(_split(raw).body)


def replace_body(raw: bytes, body: str) -> bytes:
    """Replace the complete body, preserving the frontmatter bytes."""
    parts = _split(raw)
    return _with_body(parts, _NEWLINE.sub(parts.newline, body).encode("utf-8"))


def append_body(raw: bytes, content: str) -> bytes:
    """Append new text, adding a line boundary only if needed."""
    if not content:
        return raw
    parts = _split(raw)
    end = parts.newline.encode("ascii")
    added = _NEWLINE.sub(parts.newline, content).encode("utf-8")
    separator = end if parts.body and not parts.body.endswith((b"\r", b"\n")) and not added.startswith(end) else b""
    return _with_body(parts, parts.body + separator + added)


def patch_body(raw: bytes, old_text: str, new_text: str) -> bytes:
    """Replace exactly one occurrence, treating CR/LF spellings as equivalent."""
    if not old_text:
        raise MarkdownError("The old text must not be empty", code="invalid_patch")
    parts = _split(raw)
    body = _decode(parts.body)
    expression = r"(?:\r\n|\r(?!\n)|(?<!\r)\n)".join(re.escape(line) for line in _NEWLINE.split(old_text))
    pattern = re.compile(expression)
    match = pattern.search(body)
    if match is None:
        raise MarkdownError("Old text was not found in the body", code="patch_not_found")
    if pattern.search(body, match.start() + 1):
        raise MarkdownError("Old text occurs more than once in the body", code="patch_ambiguous")
    newline = _line_ending(match[0].encode("utf-8"), parts.newline)
    edited = body[:match.start()] + _NEWLINE.sub(newline, new_text) + body[match.end():]
    return _with_body(parts, edited.encode("utf-8"))


def _scan(body: str) -> tuple[tuple[Section, ...], list[tuple[int, str]]]:
    headings: list[tuple[int, str, int, int]] = []
    lines: list[tuple[int, str]] = []
    fence = ""
    offset = 0
    for raw_line in re.split(r"(?<=\n)|(?<=\r)(?!\n)", body):
        start = offset
        offset += len(raw_line)
        line = raw_line.rstrip("\r\n")
        marker = _FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if marker and (marker[1][0] == "~" or "`" not in marker[2]):
            fence = marker[1]
            continue
        heading = _ATX.match(line)
        if heading:
            title = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", heading[2]).strip()
            headings.append((len(heading[1]), title, start, offset))
        else:
            lines.append((start, line))

    sections: list[Section] = []
    next_offsets = [len(body)] * 7
    for index in range(len(headings) - 1, -1, -1):
        level, title, start, content_start = headings[index]
        sections.append(Section(index, level, title, start, next_offsets[level], content_start))
        for closing_level in range(level, len(next_offsets)):
            next_offsets[closing_level] = start
    return tuple(reversed(sections)), lines


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _strings(value: object, *, allow_scalar: bool = False) -> tuple[str, ...]:
    if isinstance(value, str) and allow_scalar:
        value = re.split(r"[,，]", value)
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        return ()
    return tuple(dict.fromkeys(text for item in value if (text := _text(item))))


def normalize_note_ref(value: str) -> str:
    """Normalize an Obsidian link target or vault-relative Markdown path."""
    target = value.split("|", 1)[0].split("#", 1)[0].strip().replace("\\", "/")
    if not target or target.startswith("/") or "\0" in target or re.match(r"^[A-Za-z][\w+.-]*:", target):
        return ""
    target = posixpath.normpath(target)
    if target in (".", "..") or target.startswith("../"):
        return ""
    return target if target.lower().endswith(".md") else f"{target}.md"


def _links(lines: list[tuple[int, str]], explicit_refs: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
    external = list(explicit_refs)
    internal = []
    for _, line in lines:
        if line.startswith(("    ", "\t")):
            continue
        line = _INLINE_CODE.sub("\x00", line)
        list_end = None
        in_list = False
        for token in _LINK_OR_OBSIDIAN.finditer(line):
            target = token[1]
            if target is None:
                list_end = token.end()
                in_list = False
                continue
            if list_end is not None:
                separator = line[list_end:token.start()]
                if (_LINK_LIST_SEPARATOR.fullmatch(separator) if in_list else not separator.strip()):
                    external.append(target)
                    list_end = token.end()
                    in_list = True
                    continue
                list_end = None
            if node := target.split("|", 1)[0].split("#", 1)[0].strip():
                internal.append(node.replace("\\", "/"))
    note_paths = [normalize_note_ref(ref) for ref in external]
    return tuple(dict.fromkeys(internal)), tuple(dict.fromkeys(path for path in note_paths if path)), "" in note_paths


def _plain(line: str) -> str:
    text = line.strip()
    if _THEMATIC_BREAK.fullmatch(text):
        return ""
    text = _LIST_MARKER.sub("", text.lstrip("> "))
    # 先保护代码内容，外层的强调和链接仍可照常去掉标记。
    marker = "\x00code"
    while marker in text:
        marker += "_"
    code = []

    def save_code(match: re.Match[str]) -> str:
        code.append(match[2])
        return f"{marker}{len(code) - 1}\x00"

    text = _INLINE_CODE.sub(save_code, text)
    text = _WIKILINK.sub(lambda link: link[1].split("|")[-1], text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = _STAR_EMPHASIS.sub(r"\2", text)
    text = _UNDERSCORE_EMPHASIS.sub(r"\2", text)
    text = " ".join(text.split())
    return re.sub(rf"{re.escape(marker)}(\d+)\x00", lambda match: code[int(match[1])], text) if code else text


def _iso_day(value: object) -> str:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str) and _DATE.fullmatch(value):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    return ""


def parse_date_range(value: object) -> tuple[str, str]:
    """Return the normalized date and its last day, or two empty strings."""
    if isinstance(value, str) and ".." in value:
        first, last = map(_iso_day, value.split("..", 1))
        return (f"{first}..{last}", last) if first and last and first <= last else ("", "")
    day = _iso_day(value)
    return day, day


def parse_markdown(
    raw: bytes,
    rel_path: str | Path,
    modules: ModuleRegistry | None = None,
    *,
    folder_policy: FolderPolicy | None = None,
    today: date | None = None,
) -> MemoryDocument:
    """Return normalized metadata plus the exact bytes and text of the body."""
    if not is_valid_memory_path(rel_path):
        raise MarkdownError("Expected a relative Markdown path inside the memory library", code="invalid_path")
    path = PurePosixPath(str(rel_path).replace("\\", "/"))
    folder = path.parts[0]
    parts = _split(raw)
    metadata = _load_metadata(parts.yaml)
    body = _decode(parts.body)
    sections, lines = _scan(body)
    warnings = []

    node_id = _text(metadata.get("id"))
    if not node_id:
        slug = re.sub(r"[^\w]+", "_", unicodedata.normalize("NFKC", path.stem).casefold()).strip("_")
        prefix = (folder_policy or default_folder_policy(folder)).id_prefix
        node_id = prefix + (slug or sha256(path.as_posix().encode()).hexdigest()[:12])
        warnings.append("missing_id")

    layer = folder_layer(folder)
    declared_layer = _text(metadata.get("layer")) if "layer" in metadata else None
    if declared_layer is not None and declared_layer not in {"L_topic", "L_detail"}:
        warnings.append("invalid_layer")
    elif declared_layer is not None and declared_layer != layer:
        warnings.append("layer_folder_mismatch")

    topic = layer == "L_topic"
    if topic and metadata.get("topics"):
        warnings.append("topic_nesting_forbidden")

    status = _text(metadata.get("status", "active"))
    pinned = normalize_pin_mode(metadata.get("pinned", False))
    if pinned is None:
        warnings.append("invalid_pinned")
        pinned = "false"
    if status not in LIFECYCLE_STATUSES:
        warnings.append("unknown_status")
        status = "active"

    module_type = _text(metadata.get("module_type")) or ("general" if topic else "")
    spec = modules.get(module_type) if modules and topic else None
    dynamic_titles = spec.dynamic_headings if spec else ("当前态势", "近期动态")
    dynamic = tuple(
        heading for heading in sections
        if topic and heading.level == 2 and any(title in heading.title for title in dynamic_titles)
    )
    snapshot = ""
    if dynamic:
        heading = dynamic[0]
        snapshot = "；".join(
            text for start, line in lines
            if heading.content_start <= start < heading.end and (text := _plain(line))
        )[:spec.snapshot_max_chars if spec else 150]

    recorded_date, anchor_date = parse_date_range(metadata.get("date"))
    updated = _iso_day(metadata.get("updated"))
    if metadata.get("date") not in (None, "") and not recorded_date:
        warnings.append("invalid_date")
    if metadata.get("updated") not in (None, "") and not updated:
        warnings.append("invalid_updated")
    if today and anchor_date > today.isoformat() and topic and not (spec and spec.future_dates):
        warnings.append("future_date")

    importance = metadata.get("importance", 3)
    if not isinstance(importance, int) or isinstance(importance, bool):
        warnings.append("invalid_importance")
        importance = 3
    elif not 1 <= importance <= 5:
        warnings.append("invalid_importance")

    link_lines = sorted([*lines, *((heading.start, heading.title) for heading in sections)])
    wikilinks, note_refs, invalid_note_ref = _links(link_lines, _strings(metadata.get("note_refs")))
    if invalid_note_ref:
        warnings.append("invalid_note_ref")

    title = _text(metadata.get("title"))
    if not title:
        title = next((heading.title for heading in sections if heading.level == 1 and heading.title), "")
        title = title or _DATE_PREFIX.sub("", path.stem) or path.stem
    keywords = _strings(metadata.get("keywords"), allow_scalar=True)
    substantive = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    has_body = any(line.strip() and not _ATX.match(line) and not _FENCE.match(line)
                   for line in substantive.splitlines())
    required = {"summary": _text(metadata.get("summary")), "keywords": keywords, "content": has_body}
    return MemoryDocument(
        id=node_id,
        rel_path=path.as_posix(),
        title=title,
        layer=layer,
        folder=folder,
        group=_text(metadata.get("group")) if topic else "",
        module_type=module_type,
        status=status,
        pinned=pinned,
        importance=max(1, min(5, importance)),
        date=recorded_date,
        anchor_date=anchor_date,
        updated=updated,
        summary=required["summary"],
        snapshot=snapshot,
        topics=() if topic else _strings(metadata.get("topics")),
        keywords=keywords,
        missing_fields=tuple(key for key,value in required.items() if not value),
        glossary_terms=_strings(metadata.get("glossary_terms")),
        note_refs=note_refs,
        updates=_strings(metadata.get("updates")),
        extends=_strings(metadata.get("extends")),
        derives=_strings(metadata.get("derives")),
        caused_by=_strings(metadata.get("caused_by")),
        succeeds_topic=_strings(metadata.get("succeeds_topic")),
        wikilinks=wikilinks,
        warnings=tuple(warnings),
        content_hash=sha256(raw).hexdigest(),
        newline=parts.newline,
        body=body,
        body_bytes=parts.body,
        sections=sections,
    )
