from datetime import date
from hashlib import sha256
from pathlib import Path

import pytest

from echomemo.config import FolderPolicy
from echomemo.markdown import (
    MarkdownError,
    append_body,
    parse_markdown,
    patch_body,
    patch_frontmatter,
    render_markdown,
    replace_body,
)
from echomemo.modules import ModuleRegistry


ROOT = Path(__file__).resolve().parents[1]
PATH = "00_Topics/示例.md"


def test_frontmatter_only_edit_preserves_bom_delimiters_yaml_comments_and_body():
    body = "# 标题\r\n\r\n正文保真\n".encode()
    source = (
        b"\xef\xbb\xbf---  \r\n"
        b"# Keep this heading comment\r\n"
        b"id: 'hub_example' # Keep this line comment\r\n"
        b"status: active\r\npinned: pinned\r\n"
        b"topics: [hub_old]\r\n"
        b"opaque: &raw {name: 'custom'}\r\n"
        b"other: *raw\r\n"
        b"---  \r\n" + body
    )
    changed = patch_frontmatter(source, {"status": "paused", "topics": ["hub_new"], "updates": ["hub_old"]})
    parsed = parse_markdown(changed, "02_Notes/示例.md")
    assert parsed.body_bytes == body
    assert parsed.content_hash == sha256(changed).hexdigest()
    assert parsed.status == "paused"
    assert parsed.pinned == "pinned"
    assert parsed.topics == ("hub_new",)
    assert parsed.updates == ("hub_old",)
    assert changed.startswith(b"\xef\xbb\xbf---  \r\n# Keep this heading comment\r\n")
    assert b"id: 'hub_example' # Keep this line comment\r\n" in changed
    assert b"opaque: &raw {name: 'custom'}\r\n" in changed
    assert b"other: *raw\r\n" in changed
    assert changed.endswith(b"---  \r\n" + body)
    assert b"\n" not in changed[: -len(body)].replace(b"\r\n", b"")


def test_comment_only_frontmatter_survives_new_metadata():
    raw = b"---\n# Human note\n\n---\n# Title\n"
    updated = patch_frontmatter(raw, {"title": "New"})
    assert b"# Human note\n\n" in updated
    assert parse_markdown(updated, PATH).title == "New"


def test_metadata_no_op_keeps_exact_original_bytes():
    raw = b"---\nstatus :    active\n---\ntext\n"
    assert patch_frontmatter(raw, {"status": "active"}) == raw


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_round_trip_for_line_endings(newline):
    raw = render_markdown(
        {"id": "hub_example", "title": "中文", "keywords": ["日志"]}, "# Header\nbody\r\n", newline=newline,
    )
    doc = parse_markdown(raw, PATH)
    assert doc.id == "hub_example"
    assert doc.body == f"# Header{newline}body{newline}"
    assert doc.newline == newline
    assert doc.read_section(section_idx=0) == doc.body


def test_metadata_without_frontmatter_preserves_original_body():
    body = "没有头部\r\nmixed\n无结尾".encode()
    original = b"\xef\xbb\xbf" + body
    assert patch_frontmatter(original, {}) == original
    changed = patch_frontmatter(original, {"id": "hub_example"})
    assert changed.startswith(b"\xef\xbb\xbf---\r\n")
    assert parse_markdown(changed, PATH).body_bytes == body


def test_body_updates_preserve_metadata_and_unmodified_mixed_line_endings():
    header = b"---\nstatus: active\n---\n"
    original = header + "first\r\nold line\nnext\r\nlast".encode()
    patched = patch_body(original, "old line\r\nnext", "更新\ntwo")
    assert patched == header + "first\r\n更新\ntwo\r\nlast".encode()
    assert append_body(patched, "tail\nend") == patched + b"\r\ntail\r\nend"
    assert append_body(patched, "\ntail") == patched + b"\r\ntail"
    assert replace_body(original, "新正文\n下一行") == header + "新正文\r\n下一行".encode()
    assert original == header + b"first\r\nold line\nnext\r\nlast"


def test_append_and_replace_add_boundary_if_final_header_has_no_newline():
    raw = b"---\r\nid: hub_empty\r\n---"
    assert append_body(raw, "new") == raw + b"\r\nnew"
    assert replace_body(raw, "new") == raw + b"\r\nnew"
    assert replace_body(raw, "") == raw


@pytest.mark.parametrize(
    ("body", "old", "code"),
    [
        ("text", "", "invalid_patch"),
        ("text", "here", "patch_not_found"),
        ("aaa", "aa", "patch_ambiguous"),
        ("one\r\ntwo\none\rtwo", "one\ntwo", "patch_ambiguous"),
    ],
)
def test_body_patch_requires_one_occurrence(body, old, code):
    with pytest.raises(MarkdownError) as error:
        patch_body(body.encode(), old, "updated")
    assert error.value.code == code


def test_section_indices_skip_fences_and_stop_at_equal_or_higher_level():
    body = (
        "# 主标题 ##\r\n开头\n## 重名\n### 子标题\n子段\n"
        "~~~markdown\n## 围栏伪标题\n~~~\n"
        "````text\n## 较短围栏不会关闭\n```\n## 仍在围栏\n````\n"
        "## 重名 #\n乙\n# 第二个一级\n丙"
    )
    doc = parse_markdown(body.encode(), PATH)
    assert [(s.section_idx, s.level, s.title) for s in doc.sections] == [
        (0, 1, "主标题"), (1, 2, "重名"), (2, 3, "子标题"), (3, 2, "重名"), (4, 1, "第二个一级"),
    ]
    assert doc.title == "主标题"
    assert doc.read_section(section_idx=1) == body[body.index("## 重名"):body.index("## 重名 #")]
    assert doc.read_section(section_idx=2).startswith("### 子标题\n")
    assert doc.read_section(section="第二个一级") == "# 第二个一级\n丙"
    assert doc.read_section() == body
    with pytest.raises(MarkdownError) as ambiguous:
        doc.read_section(section="重名")
    assert ambiguous.value.code == "ambiguous_section"
    assert ambiguous.value.section_indices == (1, 3)
    for bad_index in (-1, 5, True):
        with pytest.raises(MarkdownError) as missing:
            doc.read_section(section_idx=bad_index)
        assert missing.value.code == "section_not_found"
    with pytest.raises(MarkdownError, match="Choose one"):
        doc.read_section(section_idx=0, section="主标题")


def test_modules_enable_custom_snapshot_without_affecting_static_summary(tmp_path):
    modules_file = tmp_path / "modules.toml"
    modules_file.write_text(
        (ROOT / "modules.toml").read_text(encoding="utf-8") + """
[modules.game_progress]
label = "游戏进度"
dynamic_headings = ["新进展"]
snapshot_max_chars = 16
""",
        encoding="utf-8",
    )
    modules = ModuleRegistry.load(modules_file)
    raw = render_markdown(
        {"id": "hub_game", "module_type": "game_progress"},
        "# 当前游戏\n\n## 我的新进展\n- **案件已完成**\n- 待探索附近区域和全部支线\n"
        "```\n不要加入快照\n```\n\n## 静态定位\n**剧情**与支线经验。\n",
    )
    doc = parse_markdown(raw, PATH, modules)
    assert doc.module_type == "game_progress"
    assert doc.snapshot == "案件已完成；待探索附近区域和全部"[:16]
    assert doc.summary == "" and "summary" in doc.missing_fields

    fallback = parse_markdown(render_markdown({"module_type": "unknown"}, "## 当前态势\n进展"), PATH, modules)
    assert fallback.module_type == "unknown"
    assert fallback.snapshot == "进展"


def test_note_refs_and_internal_links_keep_their_own_scope():
    raw = render_markdown(
        {"note_refs": [r"引用\手册", "../越界", r"C:\绝对", "https://example.invalid/doc"]},
        "# 标题 [[hub_link#outline|链接]]\n"
        "[[内部路径|别名]] [[单条#小节]] [[单条|重复]]\n"
        "`[[行内代码]]` ![[附件.png]] \\[[转义]]\n"
        "Obsidian：[[引用/手册.md#第一节|手册]] [[材料/记录|记事]]\n"
        "```\nObsidian：[[围栏/文件]]\n[[围栏链接]]\n```\n",
    )
    doc = parse_markdown(raw, PATH)
    assert doc.wikilinks == ("hub_link", "内部路径", "单条")
    assert doc.note_refs == ("引用/手册.md", "材料/记录.md")
    assert "invalid_note_ref" in doc.warnings


def test_snapshot_keeps_identifiers_without_turning_body_into_summary():
    doc = parse_markdown(render_markdown(
        {"id": "hub_demo"},
        "foo_bar_baz __粗体__ 和 **`call  *keep* x_y_z`**。\n\n"
        "## 当前态势\n- build_mode_debug、_强调_、``compare `token` foo_bar_baz``\n",
    ), PATH)
    assert doc.summary == "" and "foo_bar_baz" in doc.body
    assert doc.snapshot == "build_mode_debug、强调、compare `token` foo_bar_baz"


def test_obsidian_markers_consume_only_adjacent_link_lists():
    doc = parse_markdown(render_markdown(
        {"id": "hub_demo"},
        "[[before]] Obsidian: [[one]][[two]], [[three]]，[[four]]、[[five]]；[[after]] "
        "再看 OBsidiAN： [[six|别名]] 和 [[inside]]。\n"
        "Obsidian: 普通叙述 [[ordinary]]。NotObsidian: [[different]]。\n"
        "Obsidian：`代码` [[not_adjacent]]。[[alias|Obsidian: 只是显示文字]]\n",
    ), PATH)
    assert doc.wikilinks == ("before", "after", "inside", "ordinary", "different", "not_adjacent", "alias")
    assert doc.note_refs == ("one.md", "two.md", "three.md", "four.md", "five.md", "six.md")


def test_metadata_and_date_validation():
    raw = "旧资料的正文".encode()
    unknown = parse_markdown(raw, "03_Journal/2026-11/2026-11-10 共同行走.md")
    assert unknown.title == "共同行走"
    assert unknown.layer == "L_detail"
    assert unknown.date == unknown.anchor_date == ""
    assert "missing_id" in unknown.warnings
    doc = parse_markdown(render_markdown(
        {
            "date": "2026-11-29..2026-12-03",
            "updated": date(2026, 12, 4),
            "status": "other",
            "importance": 12,
            "keywords": "重试,锁，锁",
            "extends": ["jnl_previous"],
        }, "first_paragraph 保持标识符",
    ), PATH)
    assert doc.date == "2026-11-29..2026-12-03"
    assert doc.anchor_date == "2026-12-03"
    assert doc.updated == "2026-12-04"
    assert doc.status == "active"
    assert "unknown_status" in doc.warnings
    assert doc.importance == 5
    assert doc.extends == ("jnl_previous",)
    assert doc.keywords == ("重试", "锁")
    assert doc.summary == "" and "first_paragraph" in doc.body

    invalid = parse_markdown(render_markdown({"date": "2026-12-31..2026-11-01"}, ""), PATH)
    assert (invalid.date, invalid.anchor_date) == ("", "")
    assert "invalid_date" in invalid.warnings


def test_folder_controls_group_mounts_and_id_prefix():
    raw = render_markdown({"layer": "L_topic", "group": "游玩记录", "topics": ["hub_game"]}, "## 当前态势\n进展")
    topic = parse_markdown(raw, "00_topics/游戏.md")
    assert (topic.folder, topic.layer, topic.group) == ("00_topics", "L_topic", "游玩记录")
    assert (topic.id, topic.snapshot, topic.topics) == ("tpc_游戏", "进展", ())
    assert "topic_nesting_forbidden" in topic.warnings

    detail = parse_markdown(raw, r"04_Games\角色扮演\游戏.MD", folder_policy=FolderPolicy(id_prefix="game_"))
    assert (detail.folder, detail.layer, detail.group) == ("04_Games", "L_detail", "")
    assert (detail.id, detail.snapshot, detail.topics) == ("game_游戏", "", ("hub_game",))
    assert detail.rel_path == "04_Games/角色扮演/游戏.MD"
    assert "layer_folder_mismatch" in detail.warnings


@pytest.mark.parametrize("folder", ["00_Topics", "阅读摘录"])
@pytest.mark.parametrize("pinned", ["false", "pinned", "core"])
def test_pin_modes_and_lifecycle_are_independent(folder, pinned):
    raw = render_markdown({"status": "completed", "pinned": pinned}, "# 内容")
    doc = parse_markdown(raw, f"{folder}/记忆.md")
    assert (doc.status, doc.pinned) == ("completed", pinned)


@pytest.mark.parametrize(
    "path",
    [
        "root.md", "/04_Games/root.md", r"D:\04_Games\root.md", "../Games/root.md",
        "Games/../root.md", "Games/./root.md", "Games//root.md", ".obsidian/root.md",
        "Games/.git/root.md", "NUL/root.md", "Games/AUX.md", "Games/invalid?.md", "Games/file.txt",
    ],
)
def test_invalid_memory_paths(path):
    with pytest.raises(MarkdownError) as error:
        parse_markdown(b"# Memory", path)
    assert error.value.code == "invalid_path"


def test_future_dates_retained_with_module_specific_warning():
    modules = ModuleRegistry.load(ROOT / "modules.toml")
    upcoming = {"date": "2027-01-05"}
    as_of = date(2026, 12, 1)
    schedule = parse_markdown(render_markdown(
        {**upcoming, "module_type": "schedule"}, "计划",
    ), PATH, modules, today=as_of)
    project = parse_markdown(render_markdown(
        {**upcoming, "module_type": "project"}, "计划",
    ), PATH, modules, today=as_of)
    assert schedule.anchor_date == project.anchor_date == "2027-01-05"
    assert "future_date" not in schedule.warnings
    assert "future_date" in project.warnings


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (b"---\na: [1,\n---\nbody", "invalid_frontmatter"),
        (b"---\n- a\n---\nbody", "invalid_frontmatter"),
        (b"---\na: 1\n", "invalid_frontmatter"),
        (b"---\na: 1\na: 2\n---\nbody", "invalid_frontmatter"),
        (b"\xff", "invalid_encoding"),
    ],
)
def test_malformed_files_return_controlled_errors(raw, code):
    with pytest.raises(MarkdownError) as error:
        parse_markdown(raw, PATH)
    assert error.value.code == code
