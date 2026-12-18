"""Apply identical direct-entry filters inside the caller's visible snapshot."""
import json


def topic_mounts(db, child_ids=None):
    where = "" if child_ids is None else " WHERE child_id IN (SELECT value FROM json_each(?))"
    args = () if child_ids is None else (json.dumps(list(child_ids)),)
    return db.execute(
        f"SELECT child_id,topic_id FROM node_topics{where} ORDER BY child_id,sort_order,topic_id", args,
    )


def selection(db, *, topics=(), folder=None, status=(), date_from=None, date_to=None, layer=None):
    clauses, args = [], []
    if topics:
        clauses.append("layer='L_detail' AND node_id IN (SELECT child_id FROM node_topics "
                       "WHERE topic_id IN (SELECT value FROM json_each(?)))")
        args.append(json.dumps(list(topics)))
    if folder:
        db.create_function("folder_key", 1, str.casefold)
        clauses.append("folder_key(folder)=?")
        args.append(folder.casefold())
    if layer:
        clauses.append("layer=?")
        args.append(layer)
    if status:
        clauses.append("status IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(list(status)))
    if date_from or date_to:
        clauses.append("raw_date<>'' AND anchor_date>=? AND substr(raw_date,1,10)<=?")
        args.extend([date_from or "", date_to or "9999-12-31"])
    return " AND ".join(clauses) or "1", args


def browse(db, *, topics_only=None, top_k=100, offset=0, include_meta=False, **filters):
    if topics_only is None:
        topics_only = not any(filters.values())
    where, args = selection(db, layer="L_topic" if topics_only else None, **filters)
    sql = f"""SELECT node_id,title,summary,folder,layer,status,raw_date,
                     updated_date,importance,pinned,topic_group,module_type FROM nodes WHERE {where}"""
    if topics_only and not any(filters.values()):
        sql += """ UNION SELECT DISTINCT topic_id,'','','','virtual','','','','','','','' FROM node_topics
                   WHERE NOT EXISTS (SELECT 1 FROM nodes WHERE node_id=topic_id AND layer='L_topic')"""
    rows = db.execute(sql + " ORDER BY folder,title,node_id LIMIT ? OFFSET ?",
                      (*args, top_k + 1, offset)).fetchall()
    entries = []
    entities = {}
    for key, title, summary, folder, layer, status, day, updated, importance, pinned, group, module in rows[:top_k]:
        entry = dict(id=key, title=title, summary=summary)
        if layer == "virtual":
            entry = dict(id=key, is_virtual=True, hint="此编号没有实体主题。按编号浏览成员，可在成员中修正归属。")
        elif layer == "L_topic":
            entry["topic"] = True
        else:
            entities[key] = entry
        if day:
            entry["date"] = day
        if status and status != "active":
            entry["status"] = status
        if include_meta and layer != "virtual":
            entry.update(folder=folder, updated=updated, importance=importance, pinned=pinned)
            if layer == "L_topic":
                entry.update(group=group, module_type=module)
        entries.append(entry)
    for child, topic in topic_mounts(db, entities):
        entities[child].setdefault("topics", []).append(topic)
    guide = "实体省略状态表示 active。"
    if topics_only:
        guide += "传 topics 看成员。传 topics_only=false 也列明细，含未归入主题的记忆。"
    return dict(catalog=entries, next_offset=offset + top_k if len(rows) > top_k else None, guide=guide)
