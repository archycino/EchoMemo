from dataclasses import replace
from datetime import datetime, timedelta
from itertools import product
from pathlib import Path
import sqlite3
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from echomemo.briefing import Briefing
from echomemo.config import load_config
from echomemo.modules import ModuleRegistry
from echomemo.writer import Writer, WriteError


PROJECT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 4, 15, tzinfo=ZoneInfo("Asia/Hong_Kong"))


@pytest.fixture
def writer(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    return Writer(config, modules=ModuleRegistry.load(PROJECT / "modules.toml"), today=NOW.date)


def add(writer, node_id, *, layer="L_detail", pinned="false", **metadata):
    fields = {"summary": f"正文 {node_id}", "keywords": [node_id], "title": node_id, "layer": layer, "pinned": pinned, "content": f"正文 {node_id}"}
    return writer.write("create", node_id=node_id, **{**fields, **metadata})


def test_optional_title_navigation_skips_visible_and_archived_details(writer):
    add(writer, "home", layer="L_topic", pinned="core")
    add(writer, "already_visible", topics=["home"])
    add(writer, "hidden_detail", summary="do not inject this summary")
    add(writer, "retired", status="archived")
    writer.config = replace(writer.config, memory=replace(writer.config.memory, max_recent_items=0))
    first = Briefing(writer, now=lambda: NOW)
    assert "[hidden_detail]" not in first.build().text
    first.close()
    writer.config = replace(writer.config, memory=replace(writer.config.memory, include_detail_titles=True))
    second = Briefing(writer, now=lambda: NOW)
    text = second.build().text
    assert text == "".join(second.preview().values())
    assert text.count("[already_visible]") == text.count("[hidden_detail]") == 1
    assert "[retired]" not in text and "do not inject this summary" not in text
    second.close()


def test_layers_navigation_and_folding(writer):
    writer.config = replace(writer.config, memory=replace(writer.config.memory, top_k_active_topics=1))
    add(writer, "core_agent", layer="L_topic", pinned="core")
    add(writer, "full_detail", pinned="core", topics=["core_agent"])
    add(writer, "stable_detail", pinned="pinned", topics=["core_agent"], summary="概要常驻明细")
    add(writer, "recent_detail", topics=["core_agent"], summary="这周的经历")
    add(writer, "archived_detail", topics=["core_agent"], status="archived",
        summary="普通归档明细", glossary_terms=["普通归档词"])
    add(writer, "archived_core", pinned="core", status="archived", glossary_terms=["核心归档词"])
    add(writer, "archived_core_topic", layer="L_topic", pinned="core", status="archived")
    add(writer, "archived_pinned_detail", pinned="pinned", status="archived",
        topics=["core_agent", "archived_core_topic"], summary="归档常驻明细", glossary_terms=["常驻归档词"])
    add(writer, "overview_pinned", layer="L_topic", pinned="pinned", group="观察记录", summary="概要常驻抽屉")
    add(writer, "overview_archived_pinned", layer="L_topic", pinned="pinned", status="archived",
        summary="归档常驻抽屉")
    add(writer, "overview_hot", layer="L_topic", importance=5, content="## 当前态势\n最热抽屉的更新")
    add(writer, "overview_folded", layer="L_topic", importance=1)
    add(writer, "overview_archived_folded", layer="L_topic", importance=5, status="archived",
        summary="普通归档抽屉概要")
    add(writer, "keyword_detail", glossary_terms=["雾灯", "风标"])
    add(writer, "keyword_detail_other", glossary_terms=["雾灯"])

    briefing = Briefing(writer, now=lambda: NOW)
    result = briefing.build()
    parts = briefing.preview()
    assert list(parts) == ["opening", "core", "topics", "recent", "glossary"]
    assert parts["opening"] == f"<{writer.config.persona.wrapper_tag}>\n{writer.config.persona.opening}\n\n"
    assert "".join(parts.values()) == result.text == briefing.build().text
    text = result.text
    assert result.status == "ok"
    assert text.index("正文 core_agent") < text.index("正文 full_detail") < text.index("概要常驻抽屉")
    archived_navigation, navigation = [
        line for line in text.splitlines() if "本脉络下可按需细读的子记忆" in line
    ]
    assert "[stable_detail]" in navigation and "[recent_detail]" in navigation
    assert "[archived_pinned_detail]（已归档）" in navigation
    assert "[archived_pinned_detail]（已归档）" in archived_navigation
    assert "[full_detail]" not in navigation and "[archived_core]" not in navigation
    assert text.count("概要常驻明细") == text.count("这周的经历") == 1
    assert "[archived_core]（已归档）\n正文 archived_core\n" in text
    assert "[archived_core_topic]（已归档）\n正文 archived_core_topic\n" in text
    assert "overview_archived_pinned [overview_archived_pinned] · 已归档\n  - 归档常驻抽屉" in text
    assert "core_agent、archived_core_topic（已归档） · 归档常驻明细" in text
    assert "正文 archived_pinned_detail" not in text
    assert "[archived_detail]" not in text and "普通归档明细" not in text
    assert "[overview_archived_folded]（已归档）" in text and "普通归档抽屉概要" not in text
    assert "普通归档词" not in text and "核心归档词" not in text and "常驻归档词" not in text
    assert "当前态势：最热抽屉的更新" in text
    assert "[overview_folded]" in text
    assert "观察记录" in text
    assert text.count("雾灯") == 1
    assert result.layers["core"] == 4
    assert result.layers["pinned_topics"] == result.layers["pinned_details"] == 2


def test_briefing_status_layer_and_pin_matrix(writer):
    statuses = {"active": "活跃", "paused": "已暂停", "completed": "已完成", "archived": "已归档"}
    writer.config = replace(writer.config, memory=replace(
        writer.config.memory, top_k_active_topics=len(statuses), max_recent_items=len(statuses),
    ))
    nodes = {}
    for layer, pin, status in product(("L_topic", "L_detail"), ("core", "pinned", "false"), statuses):
        node_id = f"{layer.removeprefix('L_')}_{pin}_{status}"
        add(writer, node_id, layer=layer, pinned=pin, status=status,
            summary=f"概要 {node_id}", content=f"全文 {node_id}")
        nodes[node_id] = layer, pin, status

    result = Briefing(writer, now=lambda: NOW).build()
    for node_id, (layer, pin, status) in nodes.items():
        label = f"[{node_id}]"
        summary = f"概要 {node_id}"
        body = f"全文 {node_id}"
        archived_marker = "（已归档）" if status == "archived" else ""
        if pin == "core":
            assert f"\n{label}{archived_marker}\n{body}\n" in result.text
        elif layer == "L_topic":
            if pin == "false" and status == "archived":
                assert f"{label}（已归档）" in result.text
                assert summary not in result.text
            else:
                assert f"- {node_id} {label} · {statuses[status]}\n  - {summary}\n" in result.text
            assert body not in result.text
        elif pin == "false" and status == "archived":
            assert label not in result.text
        else:
            line = next(line for line in result.text.splitlines() if label in line)
            assert line.startswith(f"- {node_id} {label}{archived_marker} · ")
            assert summary in line and body not in result.text

    for tier, count in (("core", 8), ("pinned_topics", 4), ("pinned_details", 4),
                        ("dynamic_topics", 3), ("folded_topics", 1), ("recent", 3)):
        assert result.layers[tier] == count


def test_long_core_keeps_all_selected_content(writer):
    body = "完整记忆" * 3000
    add(writer, "drawer", layer="L_topic", pinned="core", content=body)
    add(writer, "child", topics=["drawer"], pinned="pinned", summary="保留摘要")
    add(writer, "other", pinned="core", status="archived")
    boot = Briefing(writer, now=lambda: NOW)
    result = boot.build()
    assert result.estimated_tokens > 6000
    assert body in result.text and "保留摘要" in result.text and "[other]（已归档）" in result.text
    assert result.layers["core_navigation"] == 1
    assert boot.build().text == result.text

def test_cache_rejects_corruption_usage_date_configuration_and_disk_changes(writer):
    clock = [NOW]
    node = add(writer, "core_agent", layer="L_topic", pinned="core")
    boot = Briefing(writer, now=lambda: clock[0])
    original = boot.build()
    assert not original.cached
    assert boot.build().cached
    boot.cache_path.write_bytes(b"broken cache")
    assert boot.build() == original

    assert writer.indexer.record_usage([node.id], "read_open", now=NOW) == 1
    assert not boot.build().cached
    assert boot.build().cached
    clock[0] += timedelta(days=1)
    assert not boot.build().cached
    assert boot.build().cached

    writer.config = replace(writer.config, persona=replace(writer.config.persona, opening_note="新的第一人称开场"))
    changed = Briefing(writer, now=lambda: clock[0])
    assert not changed.build().cached
    assert "新的第一人称开场" in changed.build().text

    path = writer.root / node.rel_path
    with path.open("ab") as stream:
        stream.write("\nObsidian 外部更新".encode("utf-8"))
    reopened = Writer(writer.config, modules=writer.modules, today=NOW.date)
    result = Briefing(reopened, now=lambda: clock[0]).build()
    assert not result.cached
    assert "Obsidian 外部更新" in result.text


def test_briefing_reports_storage_failure(writer):
    add(writer, "core_agent", layer="L_topic", pinned="core")
    add(writer, "core_archived", pinned="core", status="archived")
    boot = Briefing(writer, now=lambda: NOW)
    with patch.object(boot, "_layout", side_effect=sqlite3.OperationalError("test error")):
        result = boot.build()
    assert result.status == "degraded"
    assert "记忆暂不可用" in result.text and result.text.endswith("</inner_memory>")


def test_unavailable_memory_root_never_returns_a_warm_cache(writer):
    add(writer, "core_agent", layer="L_topic", pinned="core")
    boot = Briefing(writer, now=lambda: NOW)
    boot.build()
    assert boot.build().cached

    writer.root.rename(writer.root.with_name("temporarily-unavailable"))
    reopened = Writer(writer.config, modules=writer.modules, today=NOW.date)
    result = Briefing(reopened, now=lambda: NOW).build()
    assert result.status == "degraded" and not result.cached
    assert "正文 core_agent" not in result.text
    assert "记忆暂不可用" in result.text


def test_prepared_write_is_recovered_before_reusing_cache(writer):
    node = add(writer, "core_agent", layer="L_topic", pinned="core")
    boot = Briefing(writer, now=lambda: NOW)
    boot.build()
    assert boot.build().cached

    def interrupt(phase, *_):
        if phase == "file_replaced":
            raise RuntimeError("simulated interruption")

    with patch.object(writer.store, "checkpoint", interrupt):
        with pytest.raises(WriteError) as interrupted:
            writer.write("append", node_id=node.id, content="恢复后可见", expected_hash=node.content_hash)
        assert interrupted.value.code == "recovery_pending"

    rebuilt = boot.build()
    assert not rebuilt.cached and "恢复后可见" in rebuilt.text
    assert boot.build().cached
    boot.close()


def test_opening_address_is_optional():
    from echomemo.config import PersonaConfig

    assert PersonaConfig(self_name="星岚").opening == "你是「星岚」。\n以下是你的记忆。"
    assert PersonaConfig(self_name="星岚", user_label="搭档").opening == "你是「星岚」。你称呼对方为「搭档」。\n以下是你的记忆。"
    custom = PersonaConfig(self_name="星岚", opening_note="早安，{角色名}。\n今天由{角色名}记录。")
    assert replace(custom, self_name="小岚").opening == "早安，小岚。\n今天由小岚记录。"
    assert replace(custom, opening_note="早安，老朋友。").opening == "早安，老朋友。"
    moved = replace(custom, opening_note="{用户称呼}，早安。我是{角色名}。", user_label="师父")
    assert moved.opening == "师父，早安。我是星岚。"
    assert replace(moved, user_label="{角色名}", self_name="{用户称呼}").opening == "{角色名}，早安。我是{用户称呼}。"
    edited = replace(moved, opening_note="你称呼对方为「{用户称呼}」。想想上回的约定。")
    assert replace(edited, user_label="用户").opening == "想想上回的约定。"
    assert replace(edited, opening_note="师父，早安。", user_label="搭档").opening == "师父，早安。"


def test_core_title_from_metadata_or_existing_heading(writer):
    writer.write("create", summary="记录摘要", keywords=["记录词"], node_id="birds", title="候鸟观测", layer="L_topic", pinned="core",
                 content="## 当前态势\n观察记录")
    writer.write("create", summary="记录摘要", keywords=["记录词"], node_id="photos", title="影像选集", layer="L_topic", pinned="core",
                 content="# 影像选集\n原始正文")
    text = Briefing(writer, now=lambda: NOW).build().text
    text = text.replace("\r\n", "\n")
    assert "候鸟观测 [birds]\n## 当前态势" in text
    assert text.count("影像选集") == 1
    assert "[photos]\n# 影像选集\n原始正文" in text


def test_topic_display_order_is_semantic_without_changing_core_priority(writer):
    for key, title, importance in [("aa", "Zulu", 2), ("bb", "Beta", 4), ("zz", "Alpha", 4)]:
        add(writer, key, layer="L_topic", pinned="pinned", title=title, importance=importance)
    text = Briefing(writer, now=lambda: NOW).build().text
    assert text.index("Alpha") < text.index("Beta") < text.index("Zulu")
