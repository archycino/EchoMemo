import os
from pathlib import Path
import subprocess

import pytest

from echomemo.cli import main
from echomemo.config import ConfigError, FolderPolicy, load_config, select_config_path
from echomemo.modules import LIFECYCLE_STATUSES, ModuleRegistry, load_modules


PROJECT = Path(__file__).resolve().parents[1]


@pytest.fixture
def local_config(tmp_path, role_config_path):
    template = (PROJECT / "config.example.toml").read_text(encoding="utf-8")
    template = template.replace('# vault_dir = "Vault"', 'vault_dir = "Vault"')
    template = template.replace("core_order_ids = []", 'core_order_ids = ["demo_core", "demo_relationship"]')
    return role_config_path(tmp_path, text=template, vault=True)


def test_default_config_and_relative_paths(local_config):
    config = load_config(local_config)
    assert (config.environment, config.profile) == ("dev", "example")
    assert config.memory.memory_dir == local_config.parent / "Memory"
    assert config.memory.vault_dir == local_config.parent / "Vault"
    assert config.memory.timezone.key == "UTC"
    assert config.memory.top_k_active_topics == 8
    assert config.memory.core_order_ids == ("demo_core", "demo_relationship")
    assert config.persona.pinned_details_heading == "常驻细则与备忘"
    assert config.data_dir == local_config.parent / ".data"
    assert config.server.port == 9726


def test_port_environment_override(local_config, monkeypatch):
    monkeypatch.setenv("ECHOMEMO_PORT", "9971")
    config = load_config(local_config)
    assert config.server.port == 9971
    monkeypatch.setenv("ECHOMEMO_PORT", "not-a-number")
    with pytest.raises(ConfigError, match="ECHOMEMO_PORT"):
        load_config(local_config)

    isolated = load_config(local_config, use_environment=False)
    assert isolated.memory.memory_dir == local_config.parent / "Memory"
    assert isolated.memory.vault_dir == local_config.parent / "Vault"
    assert isolated.server.port == 9726


def test_config_can_omit_pinned_details_heading(local_config):
    content = local_config.read_text(encoding="utf-8")
    content = "\n".join(line for line in content.splitlines() if not line.startswith("pinned_details_heading ="))
    local_config.write_text(content, encoding="utf-8")

    config = load_config(local_config)
    assert config.memory.core_order_ids[0] == "demo_core"
    assert config.persona.pinned_details_heading == "常驻细则与备忘"


def test_unknown_memory_key_is_rejected(local_config):
    local_config.write_text(local_config.read_text(encoding="utf-8").replace("core_order_ids =", "boot_core_ids ="), encoding="utf-8")
    with pytest.raises(ConfigError, match="boot_core_ids"):
        load_config(local_config)


def test_default_folder_policies_are_case_insensitive(local_config):
    config = load_config(local_config)

    assert config.folder_policy("00_topics") == FolderPolicy(id_prefix="tpc_", half_life_days=None)
    assert config.folder_policy("01_PROFILES") == FolderPolicy(
        id_prefix="prf_", half_life_days=180.0, recency_amplitude=0.15,
    )
    assert config.folder_policy("02_Notes") == FolderPolicy(id_prefix="note_")
    assert config.folder_policy("03_Journal") == FolderPolicy(
        id_prefix="jnl_", half_life_days=30.0, recency_amplitude=0.60,
        monthly_archive=True, protect_shrink=True,
    )
    assert config.folder_policy("自定义专题") == FolderPolicy()


def test_folder_policy_overrides_keep_unspecified_defaults(local_config):
    content = local_config.read_text(encoding="utf-8")
    local_config.write_text(content + """
[folders.04_Games]
id_prefix = "game_"
half_life_days = 45
recency_amplitude = 0.45
monthly_archive = true
protect_shrink = true

[folders.03_JOURNAL]
protect_shrink = false
""", encoding="utf-8")

    config = load_config(local_config)
    assert config.folder_policy("04_games") == FolderPolicy("game_", 45.0, 0.45, True, True)
    assert config.folder_policy("03_Journal").monthly_archive
    assert not config.folder_policy("03_Journal").protect_shrink


@pytest.mark.parametrize(
    ("policy", "key"),
    [
        ('[folders.".obsidian"]', 'folders..obsidian'),
        ('[folders."NUL.data"]', 'folders.NUL.data'),
        ('[folders.Notes]\n[folders.notes]', 'folders.notes'),
        ('[folders.Notes]\nmonthly_archive = 1', 'folders.Notes.monthly_archive'),
        ('[folders.Notes]\nhalf_life_days = 0', 'folders.Notes.half_life_days'),
        ('[folders.Notes]\nrecency_amplitude = inf', 'folders.Notes.recency_amplitude'),
    ],
)
def test_invalid_folder_policy_is_rejected(local_config, policy, key):
    content = local_config.read_text(encoding="utf-8")
    local_config.write_text(f"{content}\n{policy}\n", encoding="utf-8")

    with pytest.raises(ConfigError) as error:
        load_config(local_config)
    assert key in str(error.value)


@pytest.mark.parametrize(
    ("before", "after", "key"),
    [
        ("UTC", "Invalid/Zone", "memory.timezone"),
        ('"inner_memory"', '"inner memory"', "persona.wrapper_tag"),
        ('"127.0.0.1"', '"0.0.0.0"', "server.host"),
        ('"demo_relationship"', '"demo_core"', "memory.core_order_ids"),
    ],
)
def test_config_field_errors(local_config, before, after, key):
    content = local_config.read_text(encoding="utf-8")
    local_config.write_text(content.replace(before, after), encoding="utf-8")
    with pytest.raises(ConfigError, match=key):
        load_config(local_config)


def test_built_in_modules_and_unknown_fallback():
    registry = ModuleRegistry.load(PROJECT / "modules.toml")
    assert set(registry.specs) == {"general", "persona", "rule", "profile", "schedule", "project", "domain", "timeline"}
    assert registry.get("unknown") is registry.get("general")
    assert registry.get("schedule").future_dates
    assert registry.get("schedule").child_half_life_days == 14
    assert not registry.get("profile").future_dates
    assert registry.get("persona").dynamic_headings == ("近期成长与体悟", "当前态势")
    assert registry.get("rule").dynamic_headings == ("近期补充与校准", "当前态势")
    assert tuple(registry.get("general").status_weights) == LIFECYCLE_STATUSES


def test_custom_module_inherits_general(tmp_path):
    config = tmp_path / "modules.toml"
    config.write_text(
        (PROJECT / "modules.toml").read_text(encoding="utf-8")
        + '\n[modules.game_progress]\nlabel = "游戏进度"\n'
        + 'dynamic_headings = ["当前进度"]\nstatus_weights = { paused = 0.3 }\n',
        encoding="utf-8",
    )
    registry = ModuleRegistry.load(config)
    spec = registry.get("game_progress")
    assert spec.type_id == "game_progress"
    assert spec.dynamic_headings == ("当前进度",)
    assert spec.status_weights["paused"] == 0.3
    assert spec.status_weights["active"] == registry.get("general").status_weights["active"]
    assert spec.snapshot_max_chars == registry.get("general").snapshot_max_chars


def test_invalid_module_weights_are_rejected(tmp_path):
    config = tmp_path / "modules.toml"
    config.write_text(
        (PROJECT / "modules.toml").read_text(encoding="utf-8")
        + "\n[modules.example]\nstatus_weights = { pinned = 0.3 }\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="modules.example.status_weights"):
        ModuleRegistry.load(config)


def test_doctor_validates_fts5_without_creating_data(local_config, capsys):
    args = ["doctor", "--config", str(local_config), "--modules", str(PROJECT / "modules.toml")]
    assert main(args) == 0
    assert "FTS5 OK" in capsys.readouterr().out
    assert not (local_config.parent / ".data").exists()

    (local_config.parent / "Memory").rmdir()
    assert main(args) == 1
    assert "Directory unavailable" in capsys.readouterr().err


def test_explicit_selection_and_environment_defaults(tmp_path, local_config, monkeypatch, capsys):
    monkeypatch.chdir(local_config.parent)
    assert main(["doctor"]) == 1
    assert "Select a role" in capsys.readouterr().err
    monkeypatch.setenv("ECHOMEMO_CONFIG", str(local_config))
    assert main(["doctor"]) == 0
    assert "Role: dev/example" in capsys.readouterr().out
    assert select_config_path(home=tmp_path, environment="dev", profile="target") == (
        tmp_path / "dev" / "target" / "config.toml"
    )
    with pytest.raises(ConfigError, match="either"):
        select_config_path(local_config, home=tmp_path, environment="dev", profile="target")


def test_unrelated_parent_config_does_not_select_or_block_a_role(tmp_path, role_config_path):
    (tmp_path / "config.toml").write_text('[editor]\ntheme = "light"\n', encoding="utf-8")
    path = role_config_path(tmp_path / "roles" / "dev" / "sample")
    assert load_config(path).path == path


def test_role_config_cannot_redirect_memory_or_nest_a_role(tmp_path, local_config):
    original = local_config.read_text(encoding="utf-8")
    local_config.write_text(original.replace("[memory]", '[memory]\nmemory_dir = "../other/Memory"'), encoding="utf-8")
    with pytest.raises(ConfigError, match="memory.memory_dir"):
        load_config(local_config)
    nested = local_config.parent / "Memory" / "nested"
    nested.mkdir()
    child = nested / "config.toml"
    child.write_text(original, encoding="utf-8")
    with pytest.raises(ConfigError, match="nested"):
        load_config(child)


def _link_directory(link, target):
    if os.name == "nt":
        subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(target)],
                       check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def test_role_cannot_load_config_from_a_linked_role_root(tmp_path, role_config_path):
    config = role_config_path(tmp_path / "real")
    alias = tmp_path / "alias"
    _link_directory(alias, config.parent)
    with pytest.raises(ConfigError, match="link"):
        load_config(alias / config.name)


@pytest.mark.parametrize("directory", ["Memory", ".data"])
def test_role_cannot_use_linked_writable_directory(tmp_path, role_config_path, directory):
    config = role_config_path(tmp_path / "first")
    other = role_config_path(tmp_path / "second")
    link = config.parent / directory
    target = other.parent / directory
    target.mkdir(exist_ok=True)
    if link.exists():
        link.rmdir()
    _link_directory(link, target)
    with pytest.raises(ConfigError, match="link"):
        load_config(config)


def test_production_external_vault_cannot_be_another_role_storage(tmp_path, role_config_path):
    main_role = role_config_path(tmp_path / "main")
    other = role_config_path(tmp_path / "other")
    main_role.write_text(
        '[profile]\nenvironment = "profiles"\nname = "main"\n[memory]\nvault_dir = "../other/Memory"\n',
        encoding="utf-8",
    )
    assert (other.parent / "Memory").exists()
    with pytest.raises(ConfigError, match="another role"):
        load_config(main_role)


def test_role_modules_overlay_bundled_defaults(local_config):
    config = load_config(local_config)
    local_config.with_name("modules.toml").write_text(
        '[modules.project]\nlabel = "海岸观测"\nstatus_weights = { paused = 0.2 }\n'
        '[modules.station]\nlabel = "观测站"\n',
        encoding="utf-8",
    )
    registry = load_modules(config)
    assert registry.get("project").label == "海岸观测"
    assert registry.get("project").status_weights["paused"] == 0.2
    assert registry.get("project").status_weights["active"] == 1.05
    assert registry.get("schedule").future_dates
    assert registry.get("station").dynamic_headings == registry.get("general").dynamic_headings


@pytest.mark.parametrize("section", ["", "memory", "persona", "server", "profile"])
def test_unknown_config_key_reports_location(local_config, section):
    original = local_config.read_text(encoding="utf-8")
    typo = 'misspelled = "ignored"\n'
    header = f"[{section}]\n"
    local_config.write_text(original.replace(header, header + typo) if section else typo + original,
                            encoding="utf-8")
    with pytest.raises(ConfigError) as error:
        load_config(local_config)
    assert (f"{section}.misspelled" if section else "misspelled") in str(error.value)
    assert "config.example.toml" in str(error.value)


def test_bundled_module_cache_tracks_bytes_and_keeps_overrides_local(local_config, monkeypatch):
    config = load_config(local_config)
    defaults = local_config.with_name("defaults.toml")
    base = (PROJECT / "modules.toml").read_text(encoding="utf-8") + "\n"
    defaults.write_text(base + '[modules.cache_example]\nlabel = "Alpha"\n', encoding="utf-8")
    monkeypatch.setattr("echomemo.modules.bundled_path", lambda _: defaults)
    local = local_config.with_name("modules.toml")
    local.write_text('[modules.cache_example]\nlabel = "Local"\n', encoding="utf-8")
    assert load_modules(config).get("cache_example").label == "Local"
    local.unlink()
    assert load_modules(config).get("cache_example").label == "Alpha"
    original = defaults.stat()
    base = (PROJECT / "modules.toml").read_text(encoding="utf-8") + "\n"
    defaults.write_text(base + '[modules.cache_example]\nlabel = "Bravo"\n', encoding="utf-8")
    os.utime(defaults, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert load_modules(config).get("cache_example").label == "Bravo"
