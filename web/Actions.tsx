import {
  customRows,
  ColumnTitles,
  FiltersBar,
  RowFacts,
  emptyFilters,
  type Sort,
} from "./OrganizeViews";
import { CalendarDays, SlidersHorizontal } from "lucide-react";
import { branchPath, CollapseTopicsButton, tree, type Branch } from "./Tree";
import {
  ChevronRight,
  Archive,
  Plus,
  Minus,
  ArrowLeftRight,
  Folder,
  Merge,
  X,
  TriangleAlert,
} from "lucide-react";
import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { ArrowRight, Check, FileText, Layers, SearchX } from "lucide-react";
import { api, binding, Failure, type Role, type Task, type View } from "./data";
import "./actions.css";
import {
  ConfirmModal,
  Disclosure,
  Modal,
  PanelState,
  SearchInput,
  ShareImpact,
} from "./PanelUI";
export { Modal } from "./PanelUI";
type Option = { id: string; title: string };
type Catalog = {
  folders: string[];
  modules: { id: string; label: string; template: string }[];
};
type Review = {
  token: string;
  changed: boolean;
  preview: {
    rows: {
      id: string;
      title: string;
      path: string;
      effect: string;
      layer?: string;
      unchanged?: boolean;
      badges?: [string, string][];
    }[];
    shares: { recipient: string; effect: string; id: string; title: string }[];
  };
};
type Result = Review | { ok: true; id?: string };
type Submit = (payload: object, destination?: string) => void;
const actions = {
  add: "调入主题",
  remove: "调出主题",
  retag: "转移挂载",
  merge: "合并主题",
  group: "分组",
  archive: "归档",
};
type Action = keyof typeof actions;

function Pick({
  label,
  options,
  ids,
  set,
}: {
  label: string;
  options: Option[];
  ids: string[];
  set: (ids: string[]) => void;
}) {
  const [q, setQuery] = useState("");
  const selected = new Set(ids);
  const term = q.trim().toLowerCase();
  const filtered = options.filter((o) =>
    (o.title + " " + o.id).toLowerCase().includes(term),
  );
  return (
    <div className="pick">
      <h3>
        {label}
        <small>已选 {ids.length}</small>
      </h3>
      {options.length > 6 && (
        <SearchInput
          placeholder="按标题或编号筛选"
          label={"筛选" + label}
          value={q}
          onValueChange={setQuery}
        />
      )}
      <div className="choices">
        {filtered.map((o) => (
          <label key={o.id}>
            <input
              type="checkbox"
              checked={selected.has(o.id)}
              onChange={(e) =>
                set(
                  e.target.checked
                    ? [...ids, o.id]
                    : ids.filter((i) => i !== o.id),
                )
              }
            />
            <span>{o.title}</span>
            <small>{o.id}</small>
          </label>
        ))}
        {!filtered.length && <small>{q ? "没有匹配项" : "暂无可选项"}</small>}
      </div>
    </div>
  );
}
export function GroupChoice({
  view,
  value,
  change,
}: {
  view: View;
  value: string;
  change: (group: string) => void;
}) {
  const groups = Array.from(
    new Set(view.nodes.map((n) => n.group).filter(Boolean)),
  ).sort((a, b) => a.localeCompare(b, "zh"));
  const [adding, setAdding] = useState(!!value && !groups.includes(value));
  const custom = adding || (!!value && !groups.includes(value));
  return (
    <div className="groupChoice">
      <label>
        分组
        <select
          aria-label="分组"
          value={custom ? "new" : value ? "g:" + value : ""}
          onChange={(e) => {
            const next = e.target.value;
            setAdding(next === "new");
            change(next.startsWith("g:") ? next.slice(2) : "");
          }}
        >
          <option value="">未分组</option>
          {groups.map((g) => (
            <option key={g} value={"g:" + g}>
              {g}
            </option>
          ))}
          <option value="new">＋ 新建分组</option>
        </select>
      </label>
      {custom && (
        <label>
          新分组名称
          <input
            autoFocus
            aria-label="新分组名称"
            placeholder="输入新分组名称"
            value={value}
            onChange={(e) => change(e.target.value)}
          />
        </label>
      )}
    </div>
  );
}

function Composer({
  view,
  task,
  catalog,
  submit,
  cancel,
  mark,
}: {
  view: View;
  task: Extract<Task, { kind: "create" }>;
  catalog: Catalog;
  submit: Submit;
  cancel: () => void;
  mark: () => void;
}) {
  const [topic, setTopic] = useState(!!task.virtual || !!task.attach),
    [title, setTitle] = useState(task.virtual || ""),
    [summary, setSummary] = useState(""),
    [terms, setTerms] = useState(""),
    [id, setId] = useState(task.virtual || ""),
    [date, setDate] = useState("");
  const [period, setPeriod] = useState(false);
  const [endDate, setEndDate] = useState("");
  const [folder, setFolder] = useState("03_Journal"),
    [group, setGroup] = useState(""),
    [parents, setParents] = useState(task.parent ? [task.parent] : []);
  const [customFolder, setCustomFolder] = useState(false);
  const [moduleId, setModuleId] = useState(
    (catalog.modules.find((m) => m.id === "general") || catalog.modules[0]).id,
  );
  const [detail, setDetail] = useState(""),
    [body, setBody] = useState("");
  const [request] = useState(() => crypto.randomUUID());
  const [confirm, ask] = useState(false);
  const bodyId = useId();
  const template = catalog.modules.find(
    (module) => module.id === moduleId,
  )?.template;
  const topics = view.nodes.filter((n) => n.layer === "L_topic");
  function create() {
    submit({
      request_id: request,
      layer: topic ? "L_topic" : "L_detail",
      title: title.trim(),
      summary: summary.trim(),
      keywords: Array.from(
        new Set(
          terms
            .split(/[,，、]/)
            .map((s) => s.trim())
            .filter(Boolean),
        ),
      ),
      node_id: id.trim() || null,
      date: period ? date + ".." + endDate : date || null,
      content: topic ? body : detail,
      folder: folder.trim(),
      group: group.trim(),
      module: moduleId,
      topics: parents,
    });
  }
  return (
    <>
      <form
        onChange={mark}
        onSubmit={(e) => {
          e.preventDefault();
          if ((topic ? detail : body).trim()) ask(true);
          else create();
        }}
      >
        {!task.virtual && !task.attach && (
          <div className="segments typeSwitch">
            <button
              type="button"
              aria-pressed={!topic}
              onClick={() => setTopic(false)}
            >
              <FileText />
              详细记忆
            </button>
            <button
              type="button"
              aria-pressed={topic}
              onClick={() => setTopic(true)}
            >
              <Layers />
              主题
            </button>
          </div>
        )}
        {task.virtual && (
          <p>沿用编号 {task.virtual}，已有挂载会自动出现在主题下。</p>
        )}
        <label className="titleField">
          标题
          <input
            autoFocus
            required
            value={title}
            placeholder="给这段记忆一个容易找到的标题"
            onChange={(e) => setTitle(e.target.value)}
          />
        </label>
        {topic ? (
          <div className="pair">
            <label>
              主题类型
              <select
                value={moduleId}
                onChange={(e) => setModuleId(e.target.value)}
              >
                {catalog.modules.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.label}
                  </option>
                ))}
              </select>
            </label>
            <GroupChoice view={view} value={group} change={setGroup} />
          </div>
        ) : (
          <>
            <label>
              保存目录
              <select
                value={customFolder ? "" : folder}
                onChange={(e) => {
                  setCustomFolder(!e.target.value);
                  setFolder(e.target.value);
                }}
              >
                {[...new Set(["03_Journal", ...catalog.folders])].map(
                  (name) => (
                    <option key={name} value={name}>
                      {(
                        {
                          "03_Journal": "日记",
                          "02_Notes": "笔记",
                          "00_Topics": "主题",
                        } as Record<string, string>
                      )[name] || name}
                    </option>
                  ),
                )}
                <option value="">新建文件夹…</option>
              </select>
            </label>
            {customFolder && (
              <label>
                新文件夹名称{" "}
                <input
                  required
                  value={folder}
                  onChange={(e) => setFolder(e.target.value)}
                />
              </label>
            )}
            <small>日记会按事件月份存放。</small>
          </>
        )}
        <label>
          摘要
          <textarea
            required
            rows={2}
            value={summary}
            placeholder="主要内容和适用情境"
            onChange={(e) => setSummary(e.target.value)}
          />
        </label>
        <label>
          关键词
          <input
            required
            value={terms}
            placeholder="别名、专名或常用说法，用逗号分隔"
            onChange={(e) => setTerms(e.target.value)}
          />
        </label>
        <div className="composerBodyHeading">
          <label htmlFor={bodyId}>正文</label>
          {topic && template?.trim() && (
            <button
              type="button"
              className="panelButton"
              onClick={() => {
                const separator = body.endsWith("\n\n")
                  ? ""
                  : body.endsWith("\n")
                    ? "\n"
                    : "\n\n";
                setBody(body.trim() ? body + separator + template : template);
                mark();
              }}
            >
              插入模板
            </button>
          )}
        </div>
        <textarea
          id={bodyId}
          required
          rows={7}
          placeholder="支持 Markdown"
          value={topic ? body : detail}
          onChange={(e) => (topic ? setBody : setDetail)(e.target.value)}
        />
        {!topic && topics.length > 0 && (
          <Disclosure
            open={topics.length <= 3 || !!task.parent}
            label={
              <>
                加入主题 ·{" "}
                {parents.length
                  ? topics
                      .filter((t) => parents.includes(t.id))
                      .map((t) => t.title)
                      .join("、")
                  : "可选"}
              </>
            }
          >
            <Pick
              label="所属主题"
              options={topics}
              ids={parents}
              set={setParents}
            />
          </Disclosure>
        )}
        <Disclosure label="日期与编号">
          <label className="check">
            <input
              type="checkbox"
              checked={period}
              onChange={(e) => setPeriod(e.target.checked)}
            />
            记录一段日期
          </label>
          <div className="pair">
            <label>
              {period ? "开始日期" : "事件日期"}
              <input
                type="date"
                required={period}
                value={date}
                onChange={(e) => setDate(e.target.value)}
              />
            </label>
            {period && (
              <label>
                结束日期{" "}
                <input
                  type="date"
                  required
                  min={date || undefined}
                  value={endDate}
                  onChange={(e) => setEndDate(e.target.value)}
                />
              </label>
            )}
            <label>
              记忆编号
              <input
                readOnly={!!task.virtual}
                placeholder="自动生成"
                value={id}
                onChange={(e) => setId(e.target.value)}
              />
            </label>
          </div>
          <small>日期留空时使用今天，编号留空时自动生成。</small>
        </Disclosure>
        <footer>
          <button className="panelButton" type="button" onClick={cancel}>
            取消
          </button>
          <button
            className="primary"
            disabled={
              !title.trim() ||
              !summary.trim() ||
              !terms.replace(/[,，、]/g, "").trim() ||
              !(topic ? body : detail).trim() ||
              (!topic && !folder.trim())
            }
          >
            <Check />
            {task.attach ? "创建并加入" : "创建并打开"}
          </button>
        </footer>
      </form>
      {confirm && (
        <ConfirmModal
          title="只创建当前这一篇？"
          confirmLabel="创建当前记忆"
          danger
          cancel={() => ask(false)}
          confirm={() => {
            ask(false);
            create();
          }}
        >
          <p>另一种记忆类型里还有编辑过的正文。创建后会放弃那份正文。</p>
        </ConfirmModal>
      )}
    </>
  );
}

function Organizer({
  view,
  node,
  archive,
  submit,
  cancel,
  dialog,
  read,
  completed,
}: {
  view: View;
  node: string;
  archive?: boolean;
  submit: Submit;
  cancel: () => void;
  completed: number;
  read?: (id: string) => void;
  dialog: (title: string, form: ReactNode, dismiss: () => void) => ReactNode;
}) {
  const [ids, setIds] = useState(archive && node ? [node] : []),
    [q, search] = useState(""),
    [fold, collapse] = useState(new Set<string>());
  const [mode, setMode] = useState(0),
    [filters, setFilters] = useState(emptyFilters),
    [sort, setSort] = useState<Sort[]>([]);
  const custom = mode === 3;
  const container = useRef<HTMLDivElement>(null);
  const top = () => container.current?.scrollTo(0, 0);
  const root = useMemo(() => tree(view, mode), [view.nodes, view.links, mode]);
  const [action, setAction] = useState<Action | undefined>(
    archive ? "archive" : undefined,
  );
  const [add, setAdd] = useState<string[]>([]),
    [remove, setRemove] = useState<string[]>([]),
    [target, setTarget] = useState(""),
    [group, setGroup] = useState(""),
    [unpin, setUnpin] = useState(false);
  const selected = new Set(ids),
    chosen = view.nodes.filter((n) => selected.has(n.id)),
    topics = view.nodes.filter((n) => n.layer === "L_topic"),
    parents = chosen.filter((n) => n.layer === "L_topic"),
    notes = chosen.filter((n) => n.layer === "L_detail");
  const names = new Map(topics.map((n) => [n.id, n.title])),
    links = view.links.filter(([id]) => selected.has(id)),
    attached = Array.from(new Set(links.map(([, p]) => p)), (id) => ({
      id,
      title: names.get(id) || id + " · 虚拟主题",
    }));
  const mixed = !!parents.length && !!notes.length,
    term = q.trim().toLowerCase();
  const available: Action[] = [];
  if (notes.length) {
    const targets = mixed ? parents : topics;
    const counts = new Map<string, number>();
    for (const [, id] of links) counts.set(id, (counts.get(id) || 0) + 1);
    if (targets.some((t) => (counts.get(t.id) || 0) < notes.length))
      available.push("add");
    if (mixed ? parents.some((t) => counts.has(t.id)) : attached.length > 0)
      available.push("remove");
    if (!mixed && attached.length) available.push("retag");
  }
  if (parents.length && !notes.length) {
    available.push("group");
    if (
      parents.length === 1 &&
      topics.some((t) => !selected.has(t.id) && t.status !== "archived")
    )
      available.push("merge");
  }
  if (chosen.length) available.push("archive");
  function start(a: Action) {
    setAdd(a === "add" ? parents.map((n) => n.id) : []);
    setRemove(
      a === "remove"
        ? parents
            .filter((n) => attached.some((p) => p.id === n.id))
            .map((n) => n.id)
        : [],
    );
    setGroup(parents[0]?.group || "");
    setUnpin(false);
    setTarget("");

    setAction(a);
  }
  function toggle(id: string) {
    setIds(selected.has(id) ? ids.filter((x) => x !== id) : [...ids, id]);
  }
  const affiliations = new Map<string, string[]>();
  for (const [child, parent] of view.links) {
    const list = affiliations.get(child) ?? [];
    list.push(names.get(parent) ?? parent);
    affiliations.set(child, list);
  }
  const visible = new Set<string>();
  const results = custom ? customRows(view.nodes, filters, sort) : [];
  function render(b: Branch, path: string, all = false): ReactNode {
    const n = b.row;
    const context = n
      ? n.layer === "L_topic"
        ? n.group || "未分组"
        : affiliations.get(n.id)?.join(" · ") || "未挂载"
      : "";
    const match =
      all ||
      !term ||
      [b.label, n?.id, n?.path, n?.date, custom ? context : ""]
        .join(" ")
        .toLowerCase()
        .includes(term);
    const children = Array.from(b.children, ([k, c]) =>
      render(c, branchPath(path, k), match),
    ).filter(Boolean);
    if (!match && !children.length) return null;
    if (n) visible.add(n.id);
    const expanded = !!term || !fold.has(path),
      topic = n?.layer === "L_topic";
    const members = !term && topic ? Array.from(b.children.keys()) : [];
    const allMembers =
      members.length > 0 && members.every((id) => selected.has(id));
    return (
      <div
        key={path}
        className={
          topic || b.virtual ? "branchTopic" : n ? "branchNote" : "branchGroup"
        }
      >
        <div className="branchLine">
          {children.length > 0 && !term ? (
            <button
              aria-label={(expanded ? "收起" : "展开") + b.label}
              aria-expanded={expanded}
              onClick={() => {
                const next = new Set(fold);
                if (expanded) next.add(path);
                else next.delete(path);
                collapse(next);
              }}
            >
              <ChevronRight />
            </button>
          ) : (
            <span className="indent" />
          )}
          {n ? (
            <label title={n.path + " · " + n.id}>
              <input
                type="checkbox"
                aria-label={n.title + " · " + n.id}
                checked={selected.has(n.id)}
                onChange={() => toggle(n.id)}
              />
              {topic ? <Layers /> : <FileText />}
              <span className="rowName">
                {b.label}
                <small>
                  {[
                    n.date || n.anchor,
                    mode !== 0 || (affiliations.get(n.id)?.length ?? 0) > 1
                      ? context
                      : "",
                  ]
                    .filter(Boolean)
                    .join("　·　")}
                </small>
              </span>
            </label>
          ) : (
            <b>{b.label}</b>
          )}
          {members.length > 0 && (
            <button
              className="selectMembers"
              onClick={() =>
                setIds(
                  allMembers
                    ? ids.filter((id) => !b.children.has(id))
                    : Array.from(new Set([...ids, ...members])),
                )
              }
            >
              {allMembers ? "取消全选记忆" : "全选记忆"}
            </button>
          )}
          {!!children.length && <small>{children.length}</small>}
          {n && read && <RowFacts row={n} read={read} />}
        </div>
        {expanded && children}
      </div>
    );
  }
  const branches = archive
    ? []
    : (custom
        ? results.map((row) =>
            render({ label: row.title, row, children: new Map() }, row.id),
          )
        : Array.from(root.children, ([k, b]) =>
            render(b, branchPath(String(mode), k)),
          )
      ).filter(Boolean);
  const outside = ids.filter((id) => !visible.has(id)).length;
  const allResults =
    visible.size > 0 && Array.from(visible).every((id) => selected.has(id));
  const tagging = action === "add" || action === "remove" || action === "retag";
  const stale = chosen.length !== ids.length;

  const previous = useRef(completed);
  useEffect(() => {
    if (previous.current !== completed) {
      previous.current = completed;
      setIds([]);
      setAction(undefined);
    }
  }, [completed]);
  const icons = {
    add: Plus,
    remove: Minus,
    retag: ArrowLeftRight,
    group: Folder,
    merge: Merge,
    archive: Archive,
  };
  const dismiss = () => (archive ? cancel() : setAction(undefined));
  return (
    <>
      {!archive && (
        <div className={"organizing mode" + mode} ref={container}>
          <div className="organizeTools">
            <div className="toolLine">
              <div className="viewModes" role="group" aria-label="整理视图">
                {(["主题树", "时间轴", "文件夹", "自定义"] as const).map(
                  (label, i) => {
                    const Icon = [
                      Layers,
                      CalendarDays,
                      Folder,
                      SlidersHorizontal,
                    ][i];
                    return (
                      <button
                        key={label}
                        aria-pressed={mode === i}
                        onClick={() => {
                          setMode(i);
                          top();
                        }}
                      >
                        <Icon />
                        {label}
                      </button>
                    );
                  },
                )}
                {mode === 0 && (
                  <CollapseTopicsButton
                    root={root}
                    closed={fold}
                    setClosed={collapse}
                    searching={!!term}
                  />
                )}
              </div>
              <div className="grow" />
              <SearchInput
                className="organizeSearch"
                placeholder="查找主题、记忆或编号"
                label="搜索整理列表"
                value={q}
                onValueChange={(value) => {
                  search(value);
                  top();
                }}
              />
            </div>
            {custom && (
              <FiltersBar
                filters={filters}
                set={(f) => {
                  setFilters(f);
                  top();
                }}
                reset={() => {
                  setFilters(emptyFilters);
                  setSort([]);
                  top();
                }}
              />
            )}
            <div className="toolLine selectionLine">
              {custom && (
                <button
                  className="selectResults"
                  disabled={!visible.size}
                  onClick={() =>
                    setIds(
                      allResults
                        ? ids.filter((id) => !visible.has(id))
                        : Array.from(new Set([...ids, ...visible])),
                    )
                  }
                >
                  {allResults ? "取消选择结果" : "全选结果"} · {visible.size}
                </button>
              )}
              {!!ids.length && (
                <small>
                  已选 {parents.length} 个主题 · {notes.length} 篇记忆
                  {outside > 0 && `（含其他结果中的 ${outside} 项）`}
                </small>
              )}
              {ids.length > 0 && (
                <button className="clearSelection" onClick={() => setIds([])}>
                  清空选择
                </button>
              )}
              <div className="grow" />
              {available.map((a) => (
                <button
                  className={"operation " + a}
                  key={a}
                  disabled={stale}
                  onClick={() => start(a)}
                >
                  {(() => {
                    const Icon = icons[a];
                    return <Icon />;
                  })()}
                  {mixed && a === "add"
                    ? "调入所选主题"
                    : mixed && a === "remove"
                      ? "调出所选主题"
                      : actions[a]}
                </button>
              ))}
              {!ids.length && !custom && (
                <small className="organizeSelectionHint">
                  勾选主题或记忆后，可调整归属、合并或归档。
                </small>
              )}
            </div>
            <ColumnTitles
              custom={custom}
              sort={sort}
              set={(s) => {
                setSort(s);
                top();
              }}
            />
          </div>
          <div className="organizeTree">
            {branches.length ? (
              branches
            ) : (
              <PanelState
                title={q || custom ? "没有匹配的主题或记忆" : "记忆库暂无内容"}
                icon={SearchX}
              >
                {q || custom
                  ? "可换个搜索词，或放宽筛选条件。"
                  : "可在阅读页新建记忆。"}
              </PanelState>
            )}
          </div>
        </div>
      )}
      {action &&
        dialog(
          actions[action],
          <>
            <div className="chosenNames">
              {chosen.slice(0, 4).map((n) => (
                <span key={n.id}>{n.title}</span>
              ))}
              {chosen.length > 4 && <small>共 {chosen.length} 项</small>}
            </div>
            {tagging && (
              <>
                <p>调整 {notes.length} 篇记忆的所属主题，其他挂载保留。</p>
                {action !== "add" && (
                  <Pick
                    label="从这些主题调出"
                    options={attached.filter(
                      (n) =>
                        (!mixed || selected.has(n.id)) && !add.includes(n.id),
                    )}
                    ids={remove}
                    set={setRemove}
                  />
                )}
                {action !== "remove" && (
                  <Pick
                    label="调入这些主题"
                    options={(mixed ? parents : topics).filter(
                      (n) => !remove.includes(n.id),
                    )}
                    ids={add}
                    set={setAdd}
                  />
                )}
              </>
            )}
            {action === "group" && (
              <GroupChoice view={view} value={group} change={setGroup} />
            )}
            {action === "merge" && (
              <>
                <p>
                  来源主题将归档，成员转挂到目标主题。两篇原文保留，目标承接来源主题。
                </p>
                <label>
                  合并到
                  <select
                    value={target}
                    onChange={(e) => setTarget(e.target.value)}
                  >
                    <option value="">选择目标主题</option>
                    {topics
                      .filter(
                        (n) => !selected.has(n.id) && n.status !== "archived",
                      )
                      .map((n) => (
                        <option key={n.id} value={n.id}>
                          {n.title} · {n.id}
                        </option>
                      ))}
                  </select>
                </label>
              </>
            )}
            {action === "archive" && (
              <>
                {!!parents.length && (
                  <p>
                    没有其他未归档主题的记忆会一起归档。单独勾选的记忆也会归档。
                  </p>
                )}
                <p>保留原文、挂载和分享，可恢复。</p>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={unpin}
                    onChange={(e) => setUnpin(e.target.checked)}
                  />
                  同时取消常驻
                </label>
              </>
            )}
            <footer>
              <button onClick={dismiss}>取消</button>
              <button
                className="primary"
                disabled={
                  stale ||
                  !ids.length ||
                  (action === "merge" && !target) ||
                  (action === "add" && !add.length) ||
                  (action === "remove" && !remove.length) ||
                  (action === "retag" && (!remove.length || !add.length))
                }
                onClick={() =>
                  submit(
                    {
                      action: tagging ? "retag" : action,
                      ids: tagging ? notes.map((n) => n.id) : ids,
                      add,
                      remove,
                      target,
                      group: group.trim(),
                      unpin,
                    },
                    action === "merge" ? target : node || ids[0],
                  )
                }
              >
                预览变更
                <ArrowRight />
              </button>
            </footer>
          </>,
          dismiss,
        )}
    </>
  );
}
export function Actions({
  role,
  view,
  task,
  close,
  done,
  completed = 0,
  read,
}: {
  role: Role;
  view: View;
  task: Task;
  close: () => void;
  done: (id: string) => void;
  completed?: number;
  read?: (id: string) => void;
}) {
  const [catalog, setCatalog] = useState<Catalog>(),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [dirty, mark] = useState(false);
  const [discard, askDiscard] = useState(false);
  const [review, setReview] = useState<
    Review & { payload: object; destination?: string }
  >();
  const creating = task.kind === "create";
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (review || error) heading.current?.scrollIntoView({ block: "start" });
  }, [review, error]);
  useEffect(() => {
    if (!creating) return;
    const c = new AbortController();
    api<Catalog>("catalog", binding(role), c.signal)
      .then(setCatalog)
      .catch((e) => {
        if (!c.signal.aborted) setError(String(e));
      });
    return () => c.abort();
  }, [role, creating]);
  useEffect(() => {
    if (!dirty && !busy) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = true;
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty, busy]);
  function cancel() {
    if (busy) return;
    if (review) {
      setReview(undefined);
      setError("");
      return;
    }
    if (dirty) askDiscard(true);
    else close();
  }
  async function submit(payload: object, destination?: string, token?: string) {
    setBusy(true);
    setError("");
    try {
      const result = await api<Result>(task.kind, {
        ...binding(role),
        ...payload,
        token,
      });
      if ("preview" in result) setReview({ ...result, payload, destination });
      else {
        setReview(undefined);
        done(result.id || destination!);
      }
    } catch (e) {
      setError(
        e instanceof Failure
          ? e.code === "invalid_path"
            ? "目录或文件名无效，请检查名称。"
            : e.code === "conflict" && creating
              ? "编号、文件名或请求与已有记录冲突。请先核对是否已创建，再调整标题或编号。"
              : e.detail?.includes("valid YYYY")
                ? "日期请填 YYYY-MM-DD 或按先后顺序填写日期范围。"
                : e.detail?.includes("node ID is invalid")
                  ? "编号可用文字、数字、下划线、点和短横线，不能以点或短横线开头。"
                  : e.message
          : "未能确认操作结果，请核对原文。" + String(e),
      );
    } finally {
      setBusy(false);
    }
  }
  function dialog(title: string, form: ReactNode, dismiss: () => void) {
    function back() {
      if (busy) return;
      setError("");
      if (review) cancel();
      else dismiss();
    }
    return (
      <>
        <Modal cancel={back}>
          <div className="actionSheet">
            <div className="sheetTitle">
              <h2 ref={heading}>{review ? "核对变更" : title}</h2>
              <button
                aria-label="关闭"
                disabled={busy}
                onClick={() => {
                  if (creating) {
                    cancel();
                    return;
                  }
                  setReview(undefined);
                  setError("");
                  dismiss();
                }}
              >
                <X />
              </button>
            </div>
            {error && (
              <div className="panelNotice" role="alert">
                {error}
              </div>
            )}
            <fieldset hidden={!!review} disabled={busy}>
              {form}
            </fieldset>
            {review && (
              <>
                {review.changed && (
                  <p role="alert">内容或分享范围已变化，请重新核对。</p>
                )}
                <Diff preview={review.preview} title={title} />
                <footer className="panelSubmit">
                  <button
                    className="panelButton"
                    disabled={busy}
                    onClick={back}
                  >
                    返回修改
                  </button>
                  {review.preview.rows.some((r) => !r.unchanged) && (
                    <button
                      className="primary"
                      disabled={busy}
                      onClick={() =>
                        submit(review.payload, review.destination, review.token)
                      }
                    >
                      {title === "归档" ? "确认归档" : "确认写入"}
                    </button>
                  )}
                </footer>
              </>
            )}
          </div>
        </Modal>
        {discard && (
          <ConfirmModal
            title="放弃新建内容？"
            confirmLabel="放弃草稿"
            cancelLabel="继续编辑"
            danger
            cancel={() => askDiscard(false)}
            confirm={close}
          >
            <p>这次填写的标题、正文和属性会丢弃。</p>
          </ConfirmModal>
        )}
      </>
    );
  }
  if (!creating)
    return (
      <Organizer
        {...{ view, submit, cancel, dialog, completed, read }}
        node={task.node}
        archive={task.archive}
      />
    );
  return dialog(
    task.attach ? "新建主题" : task.virtual ? "补建主题" : "新建记忆",
    catalog ? (
      <Composer
        {...{ view, task, catalog, submit, cancel }}
        mark={() => mark(true)}
      />
    ) : (
      <PanelState title="正在读取新建选项…" loading />
    ),
    cancel,
  );
}
function Diff({
  preview: { rows, shares },
  title,
}: {
  preview: Review["preview"];
  title: string;
}) {
  const kept = rows.filter((r) => r.unchanged).length;
  const cascade = rows.filter((r) =>
    r.badges?.some(
      ([kind, label]) => kind === "archive" && label === "随主题归档",
    ),
  ).length;
  return (
    <>
      <div className="diffSummary">
        <b>{title}</b>
        <span>
          {kept === rows.length
            ? "全部保持原样，无需写入"
            : `变更 ${rows.length - kept} 项`}
        </span>
        {kept > 0 && kept < rows.length && (
          <span className="keptCount">不变 {kept} 项</span>
        )}
        {cascade > 0 && <span>含 {cascade} 篇随主题归档</span>}
      </div>
      <ul className="diffList">
        {rows.map((r) => (
          <li key={r.id} className={r.unchanged ? "keptRow" : undefined}>
            <div className="diffName">
              {r.layer === "L_topic" ? <Layers /> : <FileText />}
              <b title={r.path + " · " + r.id}>{r.title}</b>
              {r.unchanged && <small>不变</small>}
            </div>
            <div className="diffBadges">
              {r.badges?.map(([kind, label], i) => (
                <span
                  key={i}
                  className={kind}
                  title={kind === "neutral" ? "保持原样" : undefined}
                >
                  {kind === "add" ? (
                    <Plus />
                  ) : kind === "remove" ? (
                    <Minus />
                  ) : kind === "archive" ? (
                    <Archive />
                  ) : kind === "warning" ? (
                    <TriangleAlert />
                  ) : null}
                  {label}
                </span>
              )) ?? <span>{r.effect}</span>}
            </div>
          </li>
        ))}
      </ul>
      {shares.length ? (
        <ShareImpact effects={shares} />
      ) : (
        <small className="shareHint">无分享变化</small>
      )}
    </>
  );
}
