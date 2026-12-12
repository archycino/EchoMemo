import pytest


@pytest.fixture(autouse=True)
def isolate_echomemo_environment(monkeypatch):
    """Keep disposable library configs authoritative in pytest and inherited subprocesses."""
    for name in ("ECHOMEMO_CONFIG", "ECHOMEMO_PORT"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def role_config_path():
    """Create an isolated role for filesystem and subprocess tests."""
    def create(root, *, text=None, vault=False):
        (root / "Memory").mkdir(parents=True, exist_ok=True)
        if vault:
            (root / "Vault").mkdir(exist_ok=True)
        if text is None:
            text = (
                '[profile]\nenvironment = "dev"\nname = "sample"\n'
                '[memory]\ntimezone = "Asia/Hong_Kong"\n'
            )
            if vault:
                text += 'vault_dir = "Vault"\n'
        config = root / "config.toml"
        config.write_text(text, encoding="utf-8")
        return config

    return create
