import gc
from pathlib import Path
from threading import Event, current_thread
from time import monotonic, sleep

import pytest

tk = pytest.importorskip("tkinter")

from echomemo import text_window
from echomemo.installer import create_profile


@pytest.fixture(scope="module")
def tk_root():
    try:
        widget = tk.Tk()
    except tk.TclError as error:
        if "display" in str(error).lower():
            pytest.skip(f"Tk display unavailable: {error}")
        raise
    widget.withdraw()
    yield widget
    widget.destroy()
    # Release Tk objects on their owning thread before other threaded suites start.
    gc.collect()


@pytest.fixture
def root(tk_root):
    yield tk_root
    for widget in tk_root.winfo_children():
        widget.destroy()


def _wait(window):
    deadline = monotonic() + 10
    while window.running and monotonic() < deadline:
        window.root.update()
        sleep(0.01)
    assert not window.running


def _click(window, label):
    widget = next(
        item for item in window.inputs
        if isinstance(item, text_window.ttk.Button) and item.cget("text") == label
    )
    widget.invoke()


def test_rebuild_window_confirms_selected_role_and_waits_for_worker(root, tmp_path, monkeypatch):
    config_file = create_profile(home=tmp_path, environment="profiles", profile="atlas")
    window = text_window.TextWindow(root)
    assert "Markdown" in root.title()
    monkeypatch.setenv("ECHOMEMO_PORT", "ignored invalid override")
    monkeypatch.setattr(text_window.filedialog, "askopenfilename", lambda **_: str(config_file))
    _click(window, "选择…")
    assert Path(window.config.get()) == config_file

    confirmations = []
    confirmed = False

    def confirm(title, detail, **options):
        confirmations.append((title, detail, options))
        return confirmed

    monkeypatch.setattr(text_window.messagebox, "askokcancel", confirm)
    caller = current_thread()
    release = Event()

    def rebuild(config):
        assert current_thread() is not caller
        assert config.path == config_file
        assert config.memory.memory_dir == config_file.parent / "Memory"
        assert release.wait(3)
        return {
            "indexed": 2, "topics": 1, "mounts": 1, "relations": 3,
            "library_id": "new-library", "backup": str(tmp_path / "before"),
            "issues": [{"rel_path": "02_Notes/wind.md", "code": "duplicate_id", "detail": "W01"}],
        }

    monkeypatch.setattr(text_window, "_rebuild", rebuild)
    _click(window, "核对并重建")
    assert not window.running
    title, details, options = confirmations[0]
    assert title == "确认原地重建"
    assert str(config_file.parent / "Memory") in details
    assert all(text in details for text in ("停用", "备份", "重新绑定", "重新确认共享"))
    assert options["default"] == text_window.messagebox.CANCEL

    confirmed = True
    _click(window, "核对并重建")
    assert window.running
    assert all(item.instate(["disabled"]) for item in window.inputs)
    window.close()
    assert root.winfo_exists()
    assert "完成后即可关闭" in window.status.get()
    release.set()
    _wait(window)
    assert "重建完成" in window.status.get()
    output = window.output.get("1.0", "end")
    assert all(text in output for text in ("已索引 2 篇", "1 个主题", "3 条关系", "new-library",
                                          "旧状态备份", "02_Notes/wind.md", "duplicate_id"))
    assert all(item.instate(["!disabled"]) for item in window.inputs)


def test_import_window_can_retry_and_open_the_new_role_for_rebuilding(root, tmp_path, monkeypatch):
    source, home = tmp_path / "source", tmp_path / "runtime"
    source.mkdir()
    create_profile(home, "profiles", "taken")
    original = b'---\nid: wind\ntitle: North gate\nsummary: Gate hours\nkeywords: [gate]\n---\nOpen at ten.\n'
    (source / "wind.md").write_bytes(original)
    directories = iter((source, home))
    monkeypatch.setattr(text_window.filedialog, "askdirectory", lambda **_: str(next(directories)))
    confirmations = []

    def confirm(_title, detail, **_options):
        confirmations.append(detail)
        return True

    monkeypatch.setattr(text_window.messagebox, "askokcancel", confirm)
    target = home / "profiles" / "atlas" / "config.toml"
    window = text_window.TextWindow(root)
    window.confirm_import()
    assert "请选择 Markdown" in window.output.get("1.0", "end")

    window._choose_directory(window.source)
    window._choose_directory(window.home)
    window.profile.set("taken")
    _click(window, "核对并导入")
    _wait(window)
    assert confirmations and str(source) in confirmations[0]
    assert window.status.get() == "导入失败。"
    assert "角色目录已存在" in window.output.get("1.0", "end")

    window.profile.set("atlas")
    _click(window, "核对并导入")
    _wait(window)
    assert window.status.get() == "导入完成。"
    assert str(target) in confirmations[1]
    assert str(target) in window.output.get("1.0", "end")
    assert "已复制 1 个 Markdown 文件" in window.output.get("1.0", "end")
    assert "未发现索引问题" in window.output.get("1.0", "end")
    memory = target.parent / "Memory" / "02_Notes" / "wind.md"
    assert memory.read_bytes() == (source / "wind.md").read_bytes() == original

    window.config.set(str(target))
    _click(window, "核对并重建")
    _wait(window)
    assert window.status.get() == "重建完成。"
    output = window.output.get("1.0", "end")
    assert all(text in output for text in ("已索引 1 篇", "新库身份", "旧状态备份"))
    assert memory.read_bytes() == original


def test_main_starts_tk_loop(root, monkeypatch):
    ran = []

    def leave_loop():
        ran.append(root.title())
        root.quit()

    monkeypatch.setattr(text_window.tk, "Tk", lambda: root)
    root.after_idle(leave_loop)
    text_window.main()
    assert ran == ["EchoMemo · Markdown 导入与重建"]
