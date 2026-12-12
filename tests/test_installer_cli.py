from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest
from ruamel.yaml import YAML

from echomemo.briefing import Briefing, read_offline_cache
from echomemo.cli import main
from echomemo.config import load_config
from echomemo.installer import InstallError, install_dreaming_skill, install_rule
from echomemo.modules import ModuleRegistry
from echomemo.writer import Writer


PROJECT = Path(__file__).resolve().parents[1]
START = b"<!-- echomemo:start -->"
END = b"<!-- echomemo:end -->"


def test_confirmed_identity_survives_repeated_init_and_boot(tmp_path, capsys):
    args = ["init", "--home", str(tmp_path), "--env", "profiles", "--profile", "cove",
            "--name", "汀舟", "--user-label", "岸长"]
    confirmed = "我叫汀舟。\n交班时先问铜铃有没有收进蓝盒。"
    assert main([*args, "--identity", confirmed]) == 0
    role = tmp_path / "profiles" / "cove"
    config = role / "config.toml"
    topic, = (role / "Memory" / "00_Topics").glob("*.md")
    originals = (config.read_bytes(), topic.read_bytes())
    assert main([*args, "--identity", "另一份介绍"]) == 1
    assert originals == (config.read_bytes(), topic.read_bytes())
    capsys.readouterr()
    assert main(["boot", "--config", str(config), "--offline"]) == 0
    boot = capsys.readouterr().out
    assert confirmed in boot and "岸长" in boot


@pytest.mark.parametrize("raw", [
    b"", b"# Personal rules", b"\xef\xbb\xbf# Existing \r\nraw\nlast",
    b"---\r\ntitle: Rules\r\n---\r\nAnother block", b"---\nkey: value\n---",
    b"# Notes\n```md\n<!-- echomemo:start -->\n<!-- echomemo:end -->\n```\n",
])
def test_rule_round_trip_is_byte_exact(tmp_path, raw):
    rules = tmp_path / "CLAUDE.md"
    rules.write_bytes(raw)
    assert install_rule(rules)
    updated = rules.read_bytes()
    if raw.startswith(b"---"):
        assert updated.startswith(raw.splitlines(keepends=True)[0])
    assert not install_rule(rules)
    assert rules.read_bytes() == updated
    assert install_rule(rules, uninstall=True)
    assert rules.read_bytes() == raw
    assert not install_rule(rules, uninstall=True)


def test_existing_marked_region_replaces_only_its_bytes(tmp_path):
    rules = tmp_path / "AGENTS.md"
    before = b"## Existing\r\n\r\n"
    after = b"\n<!-- other-client-rules:start -->\nUnrelated rules\n<!-- other-client-rules:end -->\n"
    rules.write_bytes(before + START + b"\nold block\n" + END + b"\n" + after)
    assert install_rule(rules)
    assert rules.read_bytes().startswith(before) and rules.read_bytes().endswith(after)
    assert install_rule(rules, uninstall=True)
    assert rules.read_bytes() == before + after


@pytest.mark.parametrize("raw", [b"---\nkey: no close", START + b"\npartial", END + b"\n" + START, b"invalid\xff"])
def test_malformed_rule_file_is_preserved(tmp_path, raw):
    rules = tmp_path / "GEMINI.md"
    rules.write_bytes(raw)
    with pytest.raises(InstallError):
        install_rule(rules)
    assert rules.read_bytes() == raw


def test_dreaming_installation_is_opt_in_and_idempotent(tmp_path, capsys):
    rules = tmp_path / "AGENTS.md"
    skills = tmp_path / ".opencode" / "skills"
    args = ["init", "--rule-file", str(rules)]
    assert main(args) == 0
    assert not skills.exists() and b"dreaming" not in rules.read_bytes()
    assert main(args + ["--skill-dir", str(skills)]) == 0
    skill = skills / "echomemo-dreaming" / "SKILL.md"
    original = skill.read_bytes()
    contents = original.decode("utf-8")
    metadata = YAML(typ="safe").load(contents.split("---", 2)[1])
    assert metadata["name"] == "echomemo-dreaming" and metadata["description"]
    assert "dream_digest" in contents and "skill.text" in contents and len(contents) < 1000
    assert main(args + ["--skill-dir", str(skills)]) == 0
    assert not install_dreaming_skill(skills) and skill.read_bytes() == original
    custom = b"\xef\xbb\xbfcustom guide\r\n"
    skill.write_bytes(custom)
    stale_rules = b"<!-- echomemo:start -->\r\nold rule\r\n<!-- echomemo:end -->\r\n"
    rules.write_bytes(stale_rules)
    assert main(args + ["--skill-dir", str(skills)]) == 1
    assert "Save it elsewhere" in capsys.readouterr().err and skill.read_bytes() == custom
    assert rules.read_bytes() == stale_rules
    assert main(args + ["--uninstall"]) == 0 and rules.read_bytes() == b""
    assert skill.read_bytes() == custom


def test_cli_uses_current_cache_then_reconciles_a_new_process_edit(tmp_path, capsys, role_config_path):
    work = tmp_path / "work"
    topic = work / "Memory" / "00_Topics" / "fixture.md"
    topic.parent.mkdir(parents=True)
    topic.write_text("---\nid: cache_fixture\npinned: core\n---\n原始条目\n", encoding="utf-8")
    config_path = role_config_path(work)
    config = load_config(config_path)
    modules = ModuleRegistry.load(PROJECT / "modules.toml")
    args = ["boot", "--offline", "--config", str(config_path)]
    with closing(Briefing(Writer(config, modules=modules))) as briefing:
        original = briefing.build()
        # Version 11 cached the generic tool guide inside Boot.
        stale = json.loads(briefing.cache_path.read_bytes())
        stale["key"][0] = 11
        stale["text"] += "用 memory_browse 翻目录"
        briefing.cache_path.write_text(json.dumps(stale), encoding="utf8")
        assert read_offline_cache(config, modules) is None
        rebuilt = briefing.build()
        assert not rebuilt.cached and rebuilt.text == original.text
    assert read_offline_cache(config, modules).text == original.text
    with patch("echomemo.service.EchoMemoService", side_effect=AssertionError("warm cache should defer the service")):
        assert main(args) == 0
    assert capsys.readouterr().out == original.text + "\n"
    with topic.open("ab") as stream:
        stream.write("更新条目\n".encode("utf-8"))
    assert read_offline_cache(config, modules) is None
    assert main(args) == 0
    assert "更新条目" in capsys.readouterr().out
    assert "更新条目" in read_offline_cache(config, modules).text


def test_cli_creates_and_selects_independent_roles(tmp_path, capsys):
    home = ["--home", str(tmp_path / "local")]
    north = [*home, "--env", "demo", "--profile", "north-example"]
    south = [*home, "--env", "demo", "--profile", "south-example"]
    assert main(["init", *north, "--sample", "north", "--user-label", "值班员"]) == 0
    assert main(["init", *south, "--sample", "south"]) == 0
    capsys.readouterr()

    assert main(["boot", "--offline", *north]) == 0
    northern = capsys.readouterr().out
    assert all(term in northern for term in ("[demo_core]", "北站助手", "值班员", "黄铜风向标"))
    assert "透明雨量桶" not in northern
    assert main(["boot", "--offline", *south]) == 0
    southern = capsys.readouterr().out
    assert all(term in southern for term in ("[demo_core]", "南站助手", "透明雨量桶"))
    assert "黄铜风向标" not in southern

    sample = tmp_path / "local" / "demo" / "north-example" / "Memory" / "00_Topics" / "交接备忘.md"
    original = sample.read_bytes()
    assert main(["init", *north, "--sample", "south"]) == 1
    assert "already exists" in capsys.readouterr().err
    assert sample.read_bytes() == original


def test_editable_core_guide_keeps_user_text_without_adding_tool_navigation(tmp_path, capsys):
    args = ["--home", str(tmp_path), "--env", "dev", "--profile", "reader"]
    assert main(["init", *args]) == 0
    guide = tmp_path / "dev/reader/Memory/00_Topics/guide.md"
    guide.write_bytes((PROJECT / "examples/recall-guide.md").read_bytes())
    assert main(["boot", "--offline", *args]) == 0
    boot = capsys.readouterr().out
    assert "我怎样回忆和记录" in boot and "查询和提示会外发" not in boot
    assert all(tool not in boot for tool in ("memory_browse", "memory_recall", "memory_read"))
    assert "已有背景够用就停" not in boot
    custom = "我自己的规则提到了 memory_browse，优先核对原始记录。"
    guide.write_text(guide.read_text("utf8") + f"\n{custom}\n", encoding="utf8")
    assert main(["boot", "--offline", *args]) == 0
    assert custom in capsys.readouterr().out


def test_host_rules_share_four_prompts_and_switch_without_duplicates(tmp_path):
    rules = tmp_path / "AGENTS.md"
    rules.write_bytes(b"keep me\r\n")
    cmd = ["init", "--rule-file", str(rules)]
    assert main(cmd) == 0
    full = rules.read_bytes()
    assert main(cmd + ["--boot-only"]) == 0
    short = rules.read_bytes()
    assert full.splitlines()[1].decode() == "## 记忆唤醒与维护（EchoMemo）"
    assert "涉及过往决定、偏好、约定、纠正或续接任务时先查再答" in full.decode()
    assert "《我怎样回忆和记录》" in short.decode() and "《我怎样回忆和记录》" not in full.decode()
    for raw in (full, short):
        assert raw.count(START) == raw.count(END) == 1
        rule = raw.decode()
        assert [line.split("**")[1] for line in rule.splitlines() if line.startswith("- **")] == [
            "唤醒", "回忆", "记录", "共享",
        ]
        for tool in ("memory_boot", "memory_recall", "memory_browse", "memory_read", "memory_write", "memory_manage"):
            assert rule.count(f"`{tool}`") == 1
        assert "不预告或播报过程" in rule and "未压缩前不重复调用" in rule and "停止读写并说明" in rule
        assert '按词查用 `memory_recall`（换大意查本库可用 `method="vector"`）' in rule
        assert "启用" not in rule and "查询和提示会外发" not in rule
        assert "无新线索就停" in rule and "证据不足如实说明" in rule
        assert "回复前主动" in rule and "不必等说“记住”" in rule and "先查重，写后核对回执" in rule
        assert "用户说不记就不写，不存秘密" in rule and "`dream_digest`" in rule
        assert "原文的“我”指来源角色" in rule and "读取或跳转须带原 `owner`，引用时注明来源" in rule
    assert main(cmd + ["--boot-only"]) == 0 and rules.read_bytes() == short
    assert main(cmd) == 0 and rules.read_bytes() == full
    assert main(cmd + ["--uninstall"]) == 0 and rules.read_bytes() == b"keep me\r\n"


def test_profile_selector_checks_config_identity(tmp_path, capsys):
    role = ["--home", str(tmp_path), "--env", "dev", "--profile", "test-role"]
    assert main(["init", *role, "--name", '新助手 🛰 "示例"']) == 0
    config_path = tmp_path / "dev" / "test-role" / "config.toml"
    assert load_config(config_path).persona.self_name == '新助手 🛰 "示例"'
    original = config_path.read_text(encoding="utf-8")
    config_path.write_text(original.replace('environment = "dev"', 'environment = "demo"'), encoding="utf-8")
    assert main(["doctor", *role]) == 1
    assert "role identity" in capsys.readouterr().err


def test_daemon_client_import_defers_the_server_and_storage_engine():
    subprocess.run([sys.executable, "-c", (
        "import sys; from echomemo.daemon import DaemonClient; "
        "assert not {'fastapi', 'jieba', 'echomemo.service', 'echomemo.writer'} & sys.modules.keys()"
    )], check=True, timeout=20)
