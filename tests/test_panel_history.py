import subprocess

import pytest

from echomemo.errors import WriteError
from echomemo.manage import _git_status
from echomemo.panel_history import review


def test_history_is_scoped_literal_and_read_only(tmp_path):
    root = tmp_path / "Memory"
    notes = root / "02_Notes"
    notes.mkdir(parents=True)

    def git(*args):
        return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True).stdout

    git("init", "-q", str(tmp_path))
    assert not review(root, None)["available"]
    git("init", "-q")
    path = "02_Notes/海岸 [1].md"
    file = root / path
    file.write_text("first\n")
    (notes / "other.txt").write_text("private")
    assert review(root, None)["entries"] == [dict(path=path, status="??")]
    assert review(root, path)["parts"] == [dict(kind="new", text=file.read_bytes().decode())]
    git("--literal-pathspecs", "add", "--", path)
    file.write_text("second\n")
    before = (root / ".git/index").read_bytes()
    staged, working = review(root, path)["parts"]
    assert staged["kind"] == "staged" and "+first" in staged["text"]
    assert working["kind"] == "working" and "+second" in working["text"]
    assert (root / ".git/index").read_bytes() == before
    for invalid in ("../outside.md", "02_Notes/other.txt", ":(glob)**", ".git/config"):
        with pytest.raises(WriteError):
            review(root, invalid)
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "baseline")
    git("--literal-pathspecs", "rm", "--cached", "--", path)
    assert review(root, None)["entries"] == [dict(path=path, status="D?")]
    assert {part["kind"] for part in review(root, path)["parts"]} == {"new", "staged"}


def test_git_readers_recognize_a_gitfile_and_handle_missing_git(tmp_path, monkeypatch):
    root = tmp_path / "Memory"
    notes = root / "02_Notes"
    notes.mkdir(parents=True)
    storage = tmp_path / "git-storage"
    subprocess.run(
        ["git", "-C", str(root), "init", "-q", "--separate-git-dir", str(storage)],
        check=True, capture_output=True,
    )
    assert (root / ".git").is_file()
    path = "02_Notes/沿岸通知.md"
    (root / path).write_bytes(b"receipt\n")
    subprocess.run(["git", "-C", str(root), "add", "--", path], check=True, capture_output=True)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "unrelated"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))
    expected = {"available": True, "entries": [{"path": path, "status": "A "}]}
    assert review(root, None) == _git_status(root) == expected

    def missing_git(*args, **kwargs):
        raise FileNotFoundError("git unavailable")

    monkeypatch.setattr(subprocess, "run", missing_git)
    assert _git_status(root) == {"available": False, "entries": []}
    with pytest.raises(WriteError, match="检查 Git"):
        review(root, None)
