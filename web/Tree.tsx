import {
  useEffect,
  useMemo,
  useState,
  type Dispatch,
  type SetStateAction,
} from "react";
import {
  CalendarDays,
  Plus,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  FileText,
  Folder,
  Layers,
} from "lucide-react";
import { SearchInput } from "./PanelUI";
import {
  api,
  binding,
  type Role,
  states,
  pins,
  type Row,
  type View,
} from "./data";

export function Dot({ status }: { status: Row["status"] }) {
  return (
    <i
      className={"dot " + status}
      title={states[status]}
      aria-label={states[status]}
    />
  );
}
export function Pin({ pin }: { pin: Row["pinned"] }) {
  return pin === "false" ? null : (
    <i
      className={"pin " + pin}
      title={pins[pin] + "常驻"}
      aria-label={pins[pin] + "常驻"}
    />
  );
}
export type Branch = {
  virtual?: string;
  label: string;
  row?: Row;
  children: Map<string, Branch>;
};
export function branchPath(parent: string, key: string) {
  return parent + "/" + encodeURIComponent(key);
}

function branch(label: string, row?: Row): Branch {
  return { label, row, children: new Map() };
}
function add(parent: Branch, key: string, label: string, row?: Row) {
  if (!parent.children.has(key)) parent.children.set(key, branch(label, row));
  return parent.children.get(key)!;
}
export function tree(view: View, mode: number) {
  const folders = mode === 2;
  if (mode === 1) {
    const root = branch("");
    const sorted = [...view.nodes].sort(
      (a, b) =>
        b.anchor.localeCompare(a.anchor) || a.title.localeCompare(b.title),
    );
    for (const n of sorted) {
      const month = n.anchor.slice(0, 7) || "日期未标注";
      add(add(root, month, month), n.id, n.title, n);
    }
    return root;
  }
  const root = branch(""),
    topics = new Map<string, Branch>(),
    rows = new Map(view.nodes.map((n) => [n.id, n])),
    attached = new Set<string>();
  for (const n of view.nodes) {
    if (folders) {
      let b = root;
      for (const part of n.path.split("/").slice(0, -1))
        b = add(b, "/" + part, part);
      add(b, n.id, n.title, n);
    } else if (n.layer === "L_topic")
      topics.set(
        n.id,
        add(add(root, "g:" + n.group, n.group || "未分组"), n.id, n.title, n),
      );
  }
  if (!folders) {
    for (const [child, parent] of view.links) {
      const n = rows.get(child);
      if (!n) continue;
      const b =
        topics.get(parent) ??
        add(add(root, "virtual", "虚拟主题"), parent, parent);
      if (!b.row) b.virtual = parent;
      add(b, n.id, n.title, n);
      attached.add(child);
    }
    for (const n of view.nodes)
      if (n.layer === "L_detail" && !attached.has(n.id))
        add(add(root, "loose", "未挂载"), n.id, n.title, n);
  }
  return root;
}

export function CollapseTopicsButton({
  root,
  closed,
  setClosed,
  searching,
}: {
  root: Branch;
  closed: Set<string>;
  setClosed: Dispatch<SetStateAction<Set<string>>>;
  searching: boolean;
}) {
  const topics = useMemo(() => {
    const paths: string[] = [];
    for (const [groupKey, group] of root.children) {
      const parent = branchPath("0", groupKey);
      for (const [key, topic] of group.children) {
        if (
          topic.children.size &&
          (topic.virtual || topic.row?.layer === "L_topic")
        )
          paths.push(branchPath(parent, key));
      }
    }
    return paths;
  }, [root]);
  const allClosed = topics.every((key) => closed.has(key));
  const label = allClosed && topics.length ? "展开所有主题" : "折叠所有主题";
  const Icon = allClosed && topics.length ? ChevronsUpDown : ChevronsDownUp;
  return (
    <button
      type="button"
      className="collapseTopics"
      aria-label={label}
      title={label}
      disabled={searching || !topics.length}
      onClick={() =>
        setClosed((previous) => {
          const next = new Set(previous);
          const expand = topics.every((key) => previous.has(key));
          for (const key of topics) {
            if (expand) next.delete(key);
            else next.add(key);
          }
          return next;
        })
      }
    >
      <Icon aria-hidden="true" />
    </button>
  );
}

export function Tree({
  view,
  selected,
  open,
  drafts,
  role,
  materialize,
}: {
  view: View;
  selected?: string;
  open: (id: string) => void;
  drafts: Set<string>;
  role: Role;
  materialize: (id: string) => void;
}) {
  const [mode, setMode] = useState(0),
    [q, setQ] = useState(""),
    [closed, setClosed] = useState(new Set<string>());
  const root = useMemo(() => tree(view, mode), [view, mode]);
  function render(b: Branch, key: string, excerpt?: string) {
    const n = b.row,
      fold = closed.has(key),
      expand = !!b.children.size;
    const toggle = () => {
      const next = new Set(closed);
      if (fold) next.delete(key);
      else next.add(key);
      setClosed(next);
    };
    return (
      <li key={key}>
        <div
          className={"entry " + (n ? "" : "folder")}
          data-selected={!!n && n.id === selected}
        >
          {expand && (
            <button
              className="twist"
              aria-expanded={!fold}
              aria-label={(fold ? "展开" : "收起") + b.label}
              onClick={toggle}
            >
              <ChevronRight />
            </button>
          )}
          <button
            className="leaf"
            title={excerpt ?? (n ? n.title + " · " + n.path : b.label)}
            aria-current={n && n.id === selected ? "page" : undefined}
            onClick={() => (n ? open(n.id) : toggle())}
          >
            {n ? (
              <>
                <Dot status={n.status} />
                {mode === 1 && excerpt === undefined && (
                  <small className="day" title={n.date}>
                    {n.anchor.slice(8) || "—"}
                  </small>
                )}
                {n.layer === "L_topic" ? (
                  <Layers aria-label="主题" />
                ) : (
                  <FileText aria-label="记忆" />
                )}
              </>
            ) : mode === 1 ? (
              <CalendarDays />
            ) : (
              <Folder />
            )}
            <span className="truncate">{b.label}</span>
            {n && drafts.has(n.id) && <small>草稿</small>}
            {n && <Pin pin={n.pinned} />}
          </button>

          {b.virtual && (
            <button
              title="按原编号补建主题"
              aria-label={"补建 " + b.virtual}
              onClick={() => materialize(b.virtual!)}
            >
              <Plus />
            </button>
          )}
        </div>
        {expand && !fold && (
          <ul>
            {Array.from(b.children, ([k, v]) => render(v, branchPath(key, k)))}
          </ul>
        )}
      </li>
    );
  }
  const term = q.trim();
  const [offset, page] = useState(0);
  const [result, setResult] = useState<{
    hits: { id: string; excerpt: string }[];
    more: boolean;
    error?: string;
  }>();
  useEffect(() => {
    setResult(undefined);
    if (!term) return;
    const c = new AbortController();
    const timer = setTimeout(
      () =>
        api<{ hits: { id: string; excerpt: string }[]; more: boolean }>(
          "search",
          { ...binding(role), text: term, offset },
          c.signal,
        )
          .then((r) => {
            if (!c.signal.aborted) setResult(r);
          })
          .catch((e) => {
            if (!c.signal.aborted)
              setResult({ hits: [], more: false, error: String(e) });
          }),
      180,
    );
    return () => {
      clearTimeout(timer);
      c.abort();
    };
  }, [term, role, offset, view.revision]);
  const lookup = useMemo(
    () => new Map(view.nodes.map((n) => [n.id, n])),
    [view.nodes],
  );
  const items = term
    ? (result?.hits || []).map((hit) => {
        const n = lookup.get(hit.id);
        return n ? render(branch(n.title, n), n.id, hit.excerpt) : null;
      })
    : Array.from(root.children, ([k, v]) =>
        render(v, branchPath(String(mode), k)),
      );
  return (
    <>
      <SearchInput
        id="filter"
        placeholder="搜索本库记忆"
        label="搜索本库记忆"
        value={q}
        maxLength={240}
        onValueChange={(value) => {
          setQ(value);
          page(0);
        }}
        onKeyDown={(e) => {
          if (
            e.key === "Enter" &&
            !e.nativeEvent.isComposing &&
            result?.hits[0]
          )
            open(result.hits[0].id);
        }}
      />
      <div className="segments">
        {["主题树", "时间轴", "文件夹"].map((s, i) => (
          <button
            key={s}
            aria-pressed={!term && mode === i}
            onClick={() => {
              setMode(i);
              page(0);
              setQ("");
            }}
          >
            {s}
          </button>
        ))}
        {mode === 0 && (
          <CollapseTopicsButton
            root={root}
            closed={closed}
            setClosed={setClosed}
            searching={!!term}
          />
        )}
      </div>
      <nav aria-label="记忆目录">
        <ul>{items}</ul>
        {!items.length && (
          <p>
            {term
              ? result?.error || (!result ? "正在查找…" : "没有匹配的记忆")
              : "目录为空"}
          </p>
        )}
        {term && (offset > 0 || result?.more) && (
          <footer>
            <button
              disabled={!offset}
              onClick={(e) => {
                page(offset - 40);
                e.currentTarget.closest("nav")?.scrollTo(0, 0);
              }}
            >
              上一页
            </button>
            <small>{offset / 40 + 1}</small>
            <button
              disabled={!result?.more}
              onClick={(e) => {
                page(offset + 40);
                e.currentTarget.closest("nav")?.scrollTo(0, 0);
              }}
            >
              下一页
            </button>
          </footer>
        )}
      </nav>
      <small>{view.nodes.length} 篇记忆</small>
    </>
  );
}
