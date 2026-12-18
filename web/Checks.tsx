import { useEffect, useRef, useState } from "react";
import {
  RefreshCw,
  GitCompare,
  ChevronRight,
  CircleCheck,
  ScanSearch,
} from "lucide-react";
import { api, binding, Failure, type Role, type Row } from "./data";
import { ReadButton } from "./Kind";
import { relations } from "./Reader";
import "./checks.css";
import ChangeReview from "./ChangeReview";
import { Disclosure, PageHeading, PanelState, SearchInput } from "./PanelUI";

function useReport<T>(
  role: Role,
  route: string,
  options: { path?: string },
  revision: number,
) {
  const { library, fingerprint } = binding(role),
    { path } = options;
  const [state, set] = useState<{
    data?: T;
    error?: string;
    revision?: number;
  }>({});
  useEffect(() => {
    const c = new AbortController();
    set({});
    api<T>(route, { library, fingerprint, path }, c.signal)
      .then((data) => {
        if (!c.signal.aborted) set({ data, revision });
      })
      .catch((e) => {
        if (!c.signal.aborted) set({ error: e.message, revision });
      });
    return () => c.abort();
  }, [library, fingerprint, route, path, revision]);
  return state;
}
type Report = {
  audit: {
    missing_fields: { id: string; fields: string[] }[];
    long_notes: { id: string; tokens: number }[];
    virtual_topics: { id: string; child_ids: string[] }[];
    orphan_details: string[];
    dangling_relations: { src_id: string; dst_id: string; rel_type: string }[];
    self_relations: { node_id: string; rel_type: string }[];
    unresolved_wikilinks: {
      node_id: string;
      target: string;
      reason: "ambiguous" | "missing";
    }[];
    missing_note_refs: { node_id: string; path: string }[];
    index_issues: { rel_path: string; code: string; detail: string }[];
    evolution_branches: { id: string; latest_candidates: { id: string }[] }[];
    evolution_cycles: string[][];
    recovery_transactions: { tx_id: string; state: string }[];
  };
};
type Finding = {
  ids: string[];
  hint: string;
  topic?: string;
  fileDetails?: string;
};
function sections(r: Report): [string, Finding[]][] {
  const a = r.audit;
  return [
    [
      "缺少必填内容",
      a.missing_fields.map((n) => ({
        ids: [n.id],
        hint:
          "缺少" +
          n.fields
            .map(
              (k) =>
                ({ summary: "摘要", keywords: "关键词", content: "正文" })[k] ??
                k,
            )
            .join("、"),
      })),
    ],
    [
      "较长的记忆",
      a.long_notes.map((n) => ({
        ids: [n.id],
        hint:
          "约 " +
          n.tokens.toLocaleString() +
          " Tokens · 超过 4,000，可考虑拆分",
      })),
    ],
    [
      "文件异常",
      a.index_issues.map((n) => ({
        ids: [],
        hint: n.rel_path + " 无法正常读取。可打开该文件检查格式。",
        fileDetails: n.code + " · " + n.detail,
      })),
    ],
    [
      "待恢复的修改",
      a.recovery_transactions.map((n) => ({
        ids: [],
        hint: "有一笔修改正在等待恢复。可刷新检查是否已完成。",
        fileDetails: n.tx_id + " · " + n.state,
      })),
    ],
    [
      "缺失的笔记",
      a.missing_note_refs.map((n) => ({ ids: [n.node_id], hint: n.path })),
    ],
    [
      "失效的关系",
      a.dangling_relations.map((n) => ({
        ids: [n.src_id],
        hint:
          "找不到关系指向的记忆（" +
          (relations[n.rel_type as keyof typeof relations] || "关联") +
          "）。",
        fileDetails: n.dst_id,
      })),
    ],
    [
      "指向自身的关系",
      a.self_relations.map((n) => ({
        ids: [n.node_id],
        hint: `“${relations[n.rel_type as keyof typeof relations] || n.rel_type}”指向本篇，请核对关系目标。`,
      })),
    ],
    [
      "未能定位的双链",
      a.unresolved_wikilinks.map((n) => ({
        ids: [n.node_id],
        hint:
          n.reason === "ambiguous"
            ? `[[${n.target}]] 有多个同名目标，可改用记忆编号。`
            : `找不到 [[${n.target}]]。请核对目标或外部笔记引用。`,
      })),
    ],
    [
      "更新关系形成循环",
      a.evolution_cycles.map((ids) => ({
        ids,
        hint: "更新关系形成循环，请核对方向",
      })),
    ],
    [
      "同一篇有多个后续版本",
      a.evolution_branches.map((n) => ({
        ids: [n.id, ...n.latest_candidates.map((x) => x.id)],
        hint: "存在多个后续版本",
      })),
    ],
    [
      "待补建主题",
      a.virtual_topics.map((n) => ({
        ids: n.child_ids,
        hint: "这些记忆关联的主题还没有原文。",
        topic: n.id,
      })),
    ],
    [
      "未归类记忆",
      a.orphan_details.map((id) => ({
        ids: [id],
        hint: "打开这篇记忆，在属性里选择所属主题。",
      })),
    ],
  ];
}
function Findings({
  name,
  items,
  titles,
  read,
  first,
  materialize,
}: {
  name: string;
  items: Finding[];
  titles: Map<string, string>;
  read: (id: string) => void;
  first: boolean;
  materialize: (id: string) => void;
}) {
  const [limit, more] = useState(30);
  return (
    <details open={first} className="findings panelDisclosure">
      <summary>
        {name}
        <span className="panelPill">{items.length} 项</span>
      </summary>
      {items.slice(0, limit).map(({ ids, hint, topic, fileDetails }, i) => (
        <div key={i} className="finding">
          {Array.from(new Set(ids)).map((id) => (
            <div key={id}>
              <span>{titles.get(id) || id}</span>
              {titles.has(id) && (
                <ReadButton title={titles.get(id)!} onClick={() => read(id)} />
              )}
            </div>
          ))}
          <p>{hint}</p>
          {topic && (
            <button className="panelButton" onClick={() => materialize(topic)}>
              补建主题
            </button>
          )}
          {fileDetails && (
            <Disclosure label="技术详情">
              <pre className="panelCode">{fileDetails}</pre>
            </Disclosure>
          )}
        </div>
      ))}
      {items.length > limit && (
        <button onClick={() => more(limit + 30)}>
          再显示 {Math.min(30, items.length - limit)} 项
        </button>
      )}
    </details>
  );
}
export function Inspection({
  role,
  nodes,
  read,
  materialize,
}: {
  role: Role;
  nodes: Row[];
  read: (id: string) => void;
  materialize: (id: string) => void;
}) {
  const [revision, refresh] = useState(0);
  const { data, error } = useReport<Report>(role, "inspect", {}, revision);
  const groups = data ? sections(data).filter(([, items]) => items.length) : [],
    titles = new Map(nodes.map((n) => [n.id, n.title]));
  return (
    <div className="checks organizing">
      <PageHeading
        title="结构异常"
        icon={ScanSearch}
        description="检查缺少的内容、断开的引用与异常归属。你可以打开原文核对。"
        actions={
          <button
            className="panelButton"
            disabled={!data && !error}
            onClick={() => refresh((n) => n + 1)}
          >
            <RefreshCw />
            刷新
          </button>
        }
      />
      {error ? (
        <PanelState title="检查未完成" error>
          {error}
        </PanelState>
      ) : !data ? (
        <PanelState title="正在检查…" loading />
      ) : (
        <>
          {groups.length ? (
            <p className="checkHint">
              {groups.length} 类线索，共{" "}
              {groups.reduce((n, [, items]) => n + items.length, 0)} 项
            </p>
          ) : (
            <PanelState title="本次未发现需要核对的线索。" icon={CircleCheck} />
          )}
          {groups.map(([name, items], i) => (
            <Findings
              key={name}
              {...{ name, items, titles, read, materialize, first: i === 0 }}
            />
          ))}
        </>
      )}
    </div>
  );
}

type Files = {
  available: boolean;
  entries: { path: string; status: string }[];
};
type Patch = {
  token: string;
  reviewed: boolean;
  parts: { kind: "staged" | "working" | "new"; text: string }[];
};
function diffBlocks(text: string, added: boolean) {
  const blocks: { style: string; lines: string[] }[] = [];
  const start = added ? -1 : text.search(/^@@ /m);
  if (start > 0) text = text.slice(start);
  for (const line of text.replace(/\r?\n$/, "").split(/\r?\n/)) {
    const style = added
      ? "added"
      : line.startsWith("@@")
        ? "hunk"
        : line.startsWith("+")
          ? "added"
          : line.startsWith("-")
            ? "removed"
            : "";
    let block = blocks.at(-1);
    if (!block || block.style !== style) {
      block = { style, lines: [] };
      blocks.push(block);
    }
    block.lines.push((added ? "+" : "") + line);
  }
  return blocks;
}
function Diff({ role, path }: { role: Role; path: string }) {
  const [rev, setRev] = useState(0),
    [marking, mark] = useState(false),
    [msg, setMsg] = useState("");
  const submitting = useRef(false);
  const { data, error, revision } = useReport<Patch>(
    role,
    "history",
    { path },
    rev,
  );
  if (revision !== rev) return <p>正在读取差异…</p>;
  if (error)
    return (
      <>
        <p role="alert">{error}</p>
        <button onClick={() => setRev((n) => n + 1)}>重新读取差异</button>
      </>
    );
  if (!data) return <p>正在读取差异…</p>;
  return (
    <>
      <p>
        来源为 Git 比对，操作者未知。可能包含上方已有写入。
        {data.parts.some((p) => p.kind === "new")
          ? "新增全文只展示当前文件，无法据此找回旧稿。"
          : ""}
        {data.parts.some((p) => p.kind !== "new")
          ? "已提交或暂存的版本可用 Git 工具核对和找回。"
          : ""}
        这里只标记这份差异，未保存的中间修改无法还原。
      </p>
      <button
        disabled={marking}
        onClick={async () => {
          if (submitting.current) return;
          submitting.current = true;
          mark(true);
          setMsg("");
          try {
            await api("changes", {
              ...binding(role),
              action: "git_mark",
              path,
              token: data.token,
              reviewed: !data.reviewed,
            });
            setRev((n) => n + 1);
          } catch (e) {
            setMsg(e instanceof Error ? e.message : String(e));
            if (
              e instanceof Failure &&
              (e.resultUnknown || e.code === "conflict")
            )
              setRev((n) => n + 1);
          } finally {
            submitting.current = false;
            mark(false);
          }
        }}
      >
        {data.reviewed ? "取消已审阅" : "标为已审阅"}
      </button>
      {msg && <p role="alert">{msg}</p>}
      {data.parts.map(({ kind, text }) => (
        <details
          className="patchPart panelDisclosure"
          key={kind}
          open={kind !== "staged" || data.parts.length === 1}
        >
          <summary>
            {{ staged: "已暂存", working: "未暂存", new: "新增全文" }[kind]}
          </summary>
          {text ? (
            <pre className="patch">
              {diffBlocks(text, kind === "new").map(({ style, lines }, i) => (
                <span className={style} key={i}>
                  {lines.join("\n")}
                </span>
              ))}
            </pre>
          ) : (
            <small>没有可显示的文本。</small>
          )}
        </details>
      ))}
    </>
  );
}
const labels: Record<string, string> = {
  A: "新增",
  M: "修改",
  D: "删除",
  U: "冲突",
  T: "类型变化",
};
function statusText(s: string) {
  if (s === "??") return "未跟踪";
  if (s === "D?") return "已暂存删除 · 同名新文件";
  if (s.includes("U") || s === "AA" || s === "DD") return "冲突";
  return [
    s[0] !== " " ? "已暂存" + (labels[s[0]] || s[0]) : "",
    s[1] !== " " ? "未暂存" + (labels[s[1]] || s[1]) : "",
  ]
    .filter(Boolean)
    .join(" · ");
}
export function HistoryPage({
  role,
  changed,
  read,
  nodes,
}: {
  role: Role;
  changed: () => void;
  read: (id: string) => void;
  nodes: Row[];
}) {
  const [query, search] = useState("");
  const [revision, refresh] = useState(0),
    [path, open] = useState("");
  const { data, error } = useReport<Files>(role, "history", {}, revision);
  return (
    <div className="checks organizing">
      <PageHeading
        title="变更审查"
        icon={GitCompare}
        description="核对本库的写入和整理记录。标为已审阅会保留记录，撤回前会列出影响。"
        actions={
          <button
            className="panelButton"
            onClick={() => {
              open("");
              refresh((n) => n + 1);
            }}
          >
            <RefreshCw />
            刷新
          </button>
        }
      />
      <SearchInput
        label="搜索变更"
        placeholder="搜索篇名、路径或事项"
        value={query}
        onValueChange={search}
      />
      <ChangeReview
        role={role}
        read={read}
        titles={new Map(nodes.map((node) => [node.id, node.title]))}
        revision={revision}
        query={query.trim()}
        changed={changed}
        refresh={() => {
          open("");
          refresh((n) => n + 1);
        }}
      />
      {data?.available && (
        <h3 className="reviewSectionTitle">
          <GitCompare /> Git 补充差异
        </h3>
      )}
      {error ? (
        <PanelState title="无法读取 Git 差异" error>
          {error}
        </PanelState>
      ) : !data ? (
        <PanelState title="正在读取 Git 差异…" loading />
      ) : !data.available ? (
        <small>此角色没有独立记忆仓，当前只显示工作台记录的修改。</small>
      ) : !data.entries.some((e) =>
          e.path.toLowerCase().includes(query.trim().toLowerCase()),
        ) ? (
        <p className="checkHint">没有匹配的 Git 差异。</p>
      ) : (
        data.entries
          .filter((e) =>
            e.path.toLowerCase().includes(query.trim().toLowerCase()),
          )
          .map((e) => (
            <section className="fileChange" key={e.path}>
              <button
                aria-expanded={path === e.path}
                onClick={() => open(path === e.path ? "" : e.path)}
              >
                <ChevronRight />
                <span>{e.path}</span>
                <small>{statusText(e.status)}</small>
              </button>
              {path === e.path && <Diff key={path} role={role} path={path} />}
            </section>
          ))
      )}
    </div>
  );
}
