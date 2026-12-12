"""Recreate a role from its Markdown alone, without opening the previous database."""
from dataclasses import replace
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory, mkdtemp

from .errors import IndexErrorState
from .indexer import Indexer
from .recovery import existing_library_id, library_lock, shared_database


def inventory(db, index):
    """Report what was actually indexed, including references without a local target."""
    indexed, topics = db.execute(
        "SELECT count(*),count(*) FILTER (WHERE layer='L_topic') FROM nodes"
    ).fetchone()
    issues = [dict(rel_path=path, code=code, detail=detail) for path, code, detail in db.execute("""
        SELECT rel_path,code,detail FROM index_issues
        UNION ALL
        SELECT n.rel_path,'virtual_topic',t.topic_id FROM node_topics t JOIN nodes n ON n.node_id=t.child_id
        WHERE NOT EXISTS (SELECT 1 FROM nodes WHERE node_id=t.topic_id AND layer='L_topic')
        UNION ALL
        SELECT n.rel_path,'missing_target',r.rel_type || ' → ' || r.dst_id
        FROM node_relations r JOIN nodes n ON n.node_id=r.src_id
        WHERE NOT EXISTS (SELECT 1 FROM nodes WHERE node_id=r.dst_id)
    """)]
    # An unresolved or ambiguous body link has no node_relations row. Use the
    # same resolver as daily indexing, including exact ID precedence.
    inputs = db.execute("""
        SELECT n.rel_path, l.wikilinks_json FROM node_link_inputs l JOIN nodes n USING(node_id)
    """)
    resolve = None
    for path, raw in inputs:
        if resolve is None:
            resolve = index.wikilink_resolver(db.execute("SELECT node_id, rel_path, title FROM nodes"))
        for link in json.loads(raw):
            if resolve(link) is None:
                issues.append(dict(rel_path=path, code="unresolved_wikilink",
                                   detail=f"[[{link}]] 未找到唯一目标，请核对编号或相对路径。"))
    for path in index.root.iterdir():
        if path.suffix.lower() == ".md" and not path.name.startswith(".") and not path.is_dir():
            issues.append(dict(rel_path=path.name, code="loose_markdown",
                               detail="原地重建只索引子目录，请将散篇放入明细目录或导入新角色。"))
    issues.sort(key=lambda issue: (issue["rel_path"], issue["code"], issue["detail"]))
    return dict(indexed=indexed, topics=topics, issues=issues,
                mounts=db.execute("SELECT count(*) FROM node_topics").fetchone()[0],
                relations=db.execute("SELECT count(*) FROM node_relations").fetchone()[0])


def _publish(root, stage):
    data = root / ".data"
    marker = root / ".echomemo-initialized"
    backup = None
    if data.exists() or marker.exists():
        parent = root.parent / ".echomemo-backups"
        if parent.resolve() != parent:
            raise IndexErrorState("Backup directory must not be a link")
        parent.mkdir(mode=0o700, exist_ok=True)
        backup = Path(mkdtemp(prefix=root.name + "-", dir=parent))
        if marker.exists():
            shutil.copy2(marker, backup / marker.name)
        if data.exists():
            data.rename(backup / data.name)
    try:
        (stage / data.name).rename(data)
        try:
            (stage / marker.name).replace(marker)
        except OSError:
            data.rename(stage / data.name)
            raise
    except OSError:
        if backup and (backup / data.name).exists():
            try:
                (backup / data.name).rename(data)
            except OSError as rollback:
                raise IndexErrorState(f"Restore the saved state from {backup} before reopening") from rollback
        raise
    return str(backup) if backup else None


def rebuild_text(config, modules):
    """Run offline. Preserve the original files, their paths and their timestamps."""
    memory = config.memory.memory_dir
    root = config.path.parent
    data = config.data_dir
    marker = root / ".echomemo-initialized"
    if (memory != root / "Memory" or data != root / ".data" or not memory.is_dir()
            or any(p.is_symlink() or p.is_junction() for p in (memory, data, marker))
            or (data.exists() and not data.is_dir())
            or (marker.exists() and (not marker.is_file() or marker.stat().st_nlink != 1))):
        raise IndexErrorState("Check the role directory, Memory, .data and identity marker before rebuilding")
    with library_lock(memory), TemporaryDirectory(prefix=".rebuild-", dir=root) as temp:
        stage = Path(temp)
        staged = replace(config, data_dir=stage / ".data")
        # Initialize only a new identity and database. The parser sees the original
        # Memory and vault paths, exactly as it will after publication.
        (stage / "Memory").mkdir()
        shared_database(stage / "Memory", staged.data_dir / "index.sqlite", config.role_key)
        index = Indexer(staged, modules, existing=True)
        index.initialize_schema()
        index.rebuild()
        with index.snapshot() as db:
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",) or db.execute("PRAGMA foreign_key_check").fetchone():
                raise IndexErrorState("The new index failed verification")
            result = inventory(db, index)
        if not result["indexed"] and result["issues"]:
            first = result["issues"][0]
            raise IndexErrorState(
                f"没有可索引的原文，未切换库。请先检查 {first['rel_path']}（{first['detail']}）"
            )
        identity = existing_library_id(stage / "Memory", config.role_key)
        backup = _publish(root, stage)
        return dict(result, config=str(config.path), library_id=identity, backup=backup,
                    notice="已从当前磁盘原文建立新库。请重新绑定客户端并核对分享和向量授权。旧状态只留在备份中。")
