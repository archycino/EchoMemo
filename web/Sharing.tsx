import { Fragment, useEffect, useRef, useState } from "react";
import {
  Plus,
  RefreshCw,
  ArrowLeft,
  Globe,
  Eye,
  SlidersHorizontal,
  ArrowUpRight,
  ArrowDownLeft,
  ChevronUp,
  Users,
  BookOpen,
  CircleMinus,
  Check,
  Undo2,
  Share2,
} from "lucide-react";
import { api, binding, states, type Role, type Row } from "./data";
import { ReadButton, Kind, kindOf } from "./Kind";
import { PageHeading, PanelState, SearchInput, usePanelToast } from "./PanelUI";
import { Body } from "./Reader";
import "./sharing.css";

type Person = { profile: string; name: string; library: string };
type Exceptions = {
  except_roles: string[];
  except_nodes: string[];
  except_topics: string[];
  except_layers: string[];
  except_folders: string[];
};
type Rule = Exceptions & {
  id: string;
  recipients: string[];
  whole: boolean;
  nodes: string[];
  reason: string;
  count: number;
  members: string[];
};
type Board = {
  people: Person[];
  rows: Rule[];
  incoming: {
    id: string;
    owner: string;
    owner_key: string;
    reason: string;
    whole: boolean;
    count: number;
    nodes: { id: string; title: string; layer: string }[];
  }[];
  unavailable: string[];
};
type Plan = Exceptions & {
  public: boolean;
  recipients: string[];
  library_wide: boolean;
  nodes: string[];
  edit?: string;
  remove: string[];
};
type Review = {
  whole: boolean;
  revision: number;
  token: string;
  count: number;

  unavailable: string[];
  changes: {
    people: string[];
    counts: number[];
    gained: string[];
    lost: string[];
    retained: Record<string, string[]>;
  }[];
  texts: {
    id: string;
    title: string;
    layer: string;
    archived: boolean;
    topics: number;
  }[];
};
const blank: Plan = {
  public: false,
  recipients: [],
  library_wide: false,
  nodes: [],
  remove: [],
  except_roles: [],
  except_nodes: [],
  except_topics: [],
  except_layers: [],
  except_folders: [],
};
type Item = { kind: string; name: string; id?: string; note?: string };
function ScopeList({
  included = [],
  excluded = [],
  read,
}: {
  included?: Item[];
  excluded?: Item[];
  read?: (id: string) => void;
}) {
  return (
    <div className="scopeList">
      {[...excluded, ...included].map((item, index) => {
        const omit = index < excluded.length;
        return (
          <div
            key={index}
            className={omit ? "scopeLine omitted" : "scopeLine"}
            title={item.id}
          >
            <span className="scopeState">
              {omit ? (
                <>
                  <CircleMinus />
                  排除
                </>
              ) : (
                <>
                  <Check />
                  包含
                </>
              )}
            </span>
            <Kind kind={item.kind} />
            <span className="scopeName">
              {item.name}
              {item.note && <small>{item.note}</small>}
            </span>
            {read &&
              item.id &&
              (item.kind === "主题" || item.kind === "记忆") && (
                <ReadButton title={item.name} onClick={() => read(item.id!)} />
              )}
          </div>
        );
      })}
    </div>
  );
}

const wholeItem = {
  kind: "整库",
  name: "全部主题和记忆",
  note: "含以后新增的内容",
};

const toggle = (items: string[], id: string) =>
  items.includes(id) ? items.filter((i) => i !== id) : [...items, id];
const folder = (n: Row) => n.path.split("/")[0];
function All({
  ids,
  value,
  set,
  label,
}: {
  ids: string[];
  value: string[];
  set: (v: string[]) => void;
  label: string;
}) {
  const selected = new Set(value),
    count = ids.filter((i) => selected.has(i)).length;
  return (
    <input
      type="checkbox"
      aria-label={label}
      disabled={!ids.length}
      checked={!!count && count === ids.length}
      ref={(e) => {
        if (e) e.indeterminate = count > 0 && count < ids.length;
      }}
      onChange={(e) => {
        const next = new Set(value);
        ids.forEach((i) => (e.target.checked ? next.add(i) : next.delete(i)));
        set([...next]);
      }}
    />
  );
}
function Compose({
  people,
  nodes,
  plan,
  set,
}: {
  people: Person[];
  nodes: Row[];
  plan: Plan;
  set: (p: Plan) => void;
}) {
  const [exclude, mode] = useState(false),
    [query, find] = useState(""),
    [layer, filter] = useState("");
  const rows = nodes.filter(
    (n) =>
      (!layer || n.layer === layer) &&
      (n.title + " " + n.id + " " + n.path)
        .toLowerCase()
        .includes(query.toLowerCase()),
  );
  const folders = [...new Set(nodes.map(folder))].sort();
  const peopleKey = plan.public ? "except_roles" : "recipients";
  const selected = exclude
    ? [...plan.except_nodes, ...plan.except_topics]
    : plan.nodes;
  const picked = new Set(selected),
    topics = new Set(
      nodes.filter((n) => n.layer === "L_topic").map((n) => n.id),
    );
  function choose(ids: string[]) {
    set(
      exclude
        ? {
            ...plan,
            except_topics: ids.filter((i) => topics.has(i)),
            except_nodes: ids.filter((i) => !topics.has(i)),
          }
        : { ...plan, nodes: ids },
    );
  }
  return (
    <div
      className={
        "shareColumns" +
        (exclude ? " excluding" : "") +
        (plan.public ? " publicPlan" : "")
      }
    >
      <section>
        <h3>
          <Users />
          接收角色
        </h3>
        <label className="publicChoice">
          <input
            type="checkbox"
            checked={plan.public}
            onChange={(e) =>
              set({
                ...plan,
                public: e.target.checked,
                recipients: [],
                except_roles: [],
              })
            }
          />
          <Globe />
          所有人（公开）
        </label>
        <p>
          {plan.public
            ? "同一工作目录下当前及未来的正式角色均可读。勾选下方角色可将其排除。"
            : "只向勾选的角色开放。以后新增的角色不会自动加入。"}
        </p>
        <label className="checkLine">
          <All
            ids={people.map((p) => (plan.public ? p.profile : p.library))}
            value={plan[peopleKey]}
            set={(v) => set({ ...plan, [peopleKey]: v })}
            label={plan.public ? "排除全部当前角色" : "全选当前角色"}
          />
          {plan.public ? "排除角色" : "选择角色"} · {plan[peopleKey].length}
        </label>
        <div className="peopleList">
          {people.map((p) => {
            const id = plan.public ? p.profile : p.library;
            return (
              <label key={id} className="checkLine">
                <input
                  type="checkbox"
                  checked={plan[peopleKey].includes(id)}
                  onChange={() =>
                    set({ ...plan, [peopleKey]: toggle(plan[peopleKey], id) })
                  }
                />
                <span>
                  {p.name}
                  <small>{p.profile}</small>
                </span>
              </label>
            );
          })}
        </div>
      </section>
      <section>
        <div className="settingsBar">
          <h3>
            <BookOpen />
            共享内容
          </h3>
          <label className="checkLine">
            <input
              type="checkbox"
              checked={plan.library_wide}
              onChange={(e) => {
                set({ ...plan, library_wide: e.target.checked, nodes: [] });
                mode(false);
              }}
            />
            整库，含未来记忆
          </label>
        </div>
        <div className="shareModes">
          <button aria-pressed={!exclude} onClick={() => mode(false)}>
            包含 · {plan.library_wide ? "整库" : plan.nodes.length}
          </button>
          <button
            className="excludeMode"
            aria-pressed={exclude}
            onClick={() => mode(true)}
          >
            排除 ·{" "}
            {plan.except_nodes.length +
              plan.except_topics.length +
              plan.except_folders.length +
              plan.except_layers.length}
          </button>
        </div>
        {exclude && (
          <>
            <p>
              仅限制这次共享。排除主题会同时排除当前和以后挂入的直属记忆，即使它也挂在其他主题下。
            </p>
            <div className="chips">
              {["L_topic", "L_detail"].map((k) => (
                <button
                  key={k}
                  aria-pressed={plan.except_layers.includes(k)}
                  onClick={() =>
                    set({
                      ...plan,
                      except_layers: toggle(plan.except_layers, k),
                    })
                  }
                >
                  {k === "L_topic" ? "全部主题正文" : "全部明细"}
                </button>
              ))}
            </div>
            <details>
              <summary>按文件夹排除 · {plan.except_folders.length}</summary>
              <div className="chips">
                {folders.map((f) => (
                  <button
                    key={f}
                    aria-pressed={plan.except_folders.includes(f)}
                    onClick={() =>
                      set({
                        ...plan,
                        except_folders: toggle(plan.except_folders, f),
                      })
                    }
                  >
                    {f}
                  </button>
                ))}
              </div>
            </details>
          </>
        )}
        {!exclude && plan.library_wide ? (
          <p>整库会持续共享新增和更新的内容。可在「排除」中缩小范围。</p>
        ) : (
          <>
            <div className="shareTools">
              <SearchInput
                className="shareSearch"
                label="筛选记忆"
                placeholder="标题、编号或路径"
                value={query}
                onValueChange={find}
              />
              <select
                aria-label="记忆类别"
                value={layer}
                onChange={(e) => filter(e.target.value)}
              >
                <option value="">全部类型</option>
                <option value="L_topic">主题</option>
                <option value="L_detail">记忆</option>
              </select>
            </div>
            <div className="shareScroll">
              <table>
                <thead>
                  <tr>
                    <th>
                      <All
                        ids={rows.map((n) => n.id)}
                        value={selected}
                        set={choose}
                        label="全选筛选结果"
                      />
                    </th>
                    <th>记忆 · {rows.length}</th>
                    <th>类型</th>
                    <th>状态</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((n) => (
                    <tr
                      key={n.id}
                      data-picked={picked.has(n.id)}
                      onClick={() => choose(toggle(selected, n.id))}
                    >
                      <td>
                        <input
                          type="checkbox"
                          aria-label={n.title + " · " + n.id}
                          checked={picked.has(n.id)}
                          onClick={(e) => e.stopPropagation()}
                          onChange={() => choose(toggle(selected, n.id))}
                        />
                      </td>
                      <td title={n.id + " · " + n.path}>{n.title}</td>
                      <td>
                        <Kind kind={kindOf(n.layer)} />
                      </td>
                      <td>{states[n.status]}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {!exclude && (
              <p>
                勾选主题会持续共享主题正文和直属记忆。移出后，如无其他授权，明细将不再可见。
              </p>
            )}
          </>
        )}
      </section>
    </div>
  );
}
function Original({
  node,
  role,
  revision,
}: {
  node: Review["texts"][number];
  role: Role;
  revision: number;
}) {
  const [doc, set] = useState<{
      body: string;
      summary: string;
      snapshot: string;
    }>(),
    [error, fail] = useState("");
  async function open() {
    if (doc) return;
    try {
      const v = await api<{
        revision: number;
        doc: { body: string; summary: string; snapshot: string } | null;
      }>("view", {
        ...binding(role),
        node: node.id,
        directory_revision: revision,
      });
      if (v.revision !== revision || !v.doc)
        throw Error("索引已变化，请返回重新预览。");
      set(v.doc);
      fail("");
    } catch (e) {
      fail((e as Error).message);
    }
  }
  return (
    <details
      className="panelDisclosure shareOriginal"
      onToggle={(e) => {
        if (e.currentTarget.open) void open();
      }}
    >
      <summary title={node.id}>
        <Kind kind={kindOf(node.layer)} /> {node.title}{" "}
        {node.archived && "已归档"} {node.topics > 1 && "多主题挂载"}
      </summary>
      <div className="panelDisclosureBody">
        {error ? (
          <PanelState title="无法读取这篇记忆" error>
            {error}
          </PanelState>
        ) : doc ? (
          <>
            {(doc.summary || doc.snapshot) && (
              <dl className="panelFacts">
                {doc.summary && (
                  <>
                    <dt>摘要</dt>
                    <dd>{doc.summary}</dd>
                  </>
                )}
                {doc.snapshot && (
                  <>
                    <dt>当前态势</dt>
                    <dd>{doc.snapshot}</dd>
                  </>
                )}
              </dl>
            )}
            <Body text={doc.body} title={node.title} />
          </>
        ) : (
          <PanelState title="正在读取原文…" loading />
        )}
      </div>
    </details>
  );
}
export function Sharing({
  read,
  visible,
  role,
  nodes,
  busy,
  lock,
  mark,
}: {
  read: (id: string, owner?: string) => void;
  visible: boolean;
  role: Role;
  nodes: Row[];
  busy: boolean;
  lock: (v: boolean) => void;
  mark: (dirty: boolean) => void;
}) {
  const [data, set] = useState<Board>(),
    [error, fail] = useState(""),
    [refresh, reload] = useState(0);
  const [incoming, direction] = useState(false),
    [plan, setPlan] = useState<Plan>(),
    [review, show] = useState<Review>(),
    [selected, pick] = useState<string[]>([]),
    [open, expand] = useState(""),
    [query, find] = useState("");
  const surface = useRef<HTMLDivElement>(null);
  const notify = usePanelToast();
  const stage = review ? "review" : plan ? "compose" : "list";
  useEffect(() => {
    surface.current?.closest(".settingsSection")?.scrollTo(0, 0);
  }, [stage]);
  const enabled = role.environment === "profiles";
  useEffect(() => () => mark(false), [mark]);
  function edit(next?: Plan) {
    setPlan(next);
    mark(!!next);
  }
  useEffect(() => {
    if (!enabled || !visible) return;
    const c = new AbortController();
    api<Board>("sharing", binding(role), c.signal)
      .then((v) => {
        if (!c.signal.aborted) set(v);
      })
      .catch((e) => {
        if (!c.signal.aborted) fail(e.message);
      });
    return () => c.abort();
  }, [role, refresh, enabled, visible]);
  const heading = (
    <PageHeading
      title="共享管理"
      icon={Share2}
      description="查看本角色发出的共享，以及从其他角色收到的只读授权。"
    />
  );
  if (!enabled)
    return (
      <>
        {heading}
        <PanelState title="此环境暂不提供共享" icon={Share2}>
          当前是 {role.environment}{" "}
          环境。只有正式角色库（profiles）之间可以共享记忆。
        </PanelState>
      </>
    );
  function reset() {
    edit(undefined);
    show(undefined);
    fail("");
    expand("");
    pick([]);
  }
  function load() {
    reset();
    set(undefined);
    reload((n) => n + 1);
  }
  async function submit(p: Plan, token = "") {
    lock(true);
    fail("");
    try {
      const result = await api<Review>("sharing/batch", {
        ...binding(role),
        ...p,
        token,
      });
      if (token) {
        load();
        notify(p.remove.length ? "已撤销所选授权。" : "已保存共享规则。");
      } else {
        edit(p);
        show(result);
      }
    } catch (e) {
      notify((e as Error).message, "error");
      if (token) {
        show(undefined);
        if (p.remove.length) edit(undefined);
      }
    } finally {
      lock(false);
    }
  }
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const item = (id: string): Item => {
    const n = byId.get(id);
    return {
      id,
      kind: n ? kindOf(n.layer) : "缺失",
      name: n?.title || "未找到原记忆",
    };
  };
  const title = (id: string) => item(id).name;
  const person = (id: string) => {
    const p = data?.people.find((r) => r.profile === id);
    return id === "*" ? "所有人（含未来角色）" : p ? p.name + " · " + id : id;
  };
  const audience = (r: Rule) => r.recipients.map(person).join("、");
  const scope = (r: Rule) => (r.whole ? "整库" : r.nodes.map(title).join("、"));
  function scopeSummary(r: Rule) {
    if (r.whole) return <Kind kind="整库" />;
    if (r.nodes.length === 1)
      return (
        <>
          <Kind kind={item(r.nodes[0]).kind} /> {scope(r)}
        </>
      );
    const counts = new Map<string, number>();
    for (const id of r.nodes) {
      const { kind } = item(id);
      counts.set(kind, (counts.get(kind) ?? 0) + 1);
    }
    return Array.from(counts, ([kind, count]) => (
      <Kind key={kind} kind={kind} count={count} />
    ));
  }
  const exclusions = (r: Exceptions): Item[] => [
    ...r.except_roles.map((i) => ({
      kind: "角色",
      name: data?.people.find((p) => p.profile === i)?.name || i,
      id: i,
    })),
    ...r.except_layers.map((i) => ({
      kind: "类别",
      name: i === "L_topic" ? "全部主题正文" : "全部明细",
    })),
    ...r.except_folders.map((name) => ({ kind: "文件夹", name })),
    ...r.except_topics.map((i) => ({ ...item(i), note: "含直属记忆" })),
    ...r.except_nodes.map(item),
  ];
  const exceptions = (r: Exceptions) =>
    exclusions(r)
      .map((x) => x.name)
      .join("、");
  const rules = new Map(
    data?.rows.map((r) => [r.id, audience(r) + " / " + scope(r)]),
  );
  const matches = (s: string) =>
    s.toLowerCase().includes(query.trim().toLowerCase());
  const rows =
    data?.rows.filter((r) =>
      matches(
        audience(r) +
          " " +
          scope(r) +
          " " +
          r.nodes.join(" ") +
          " " +
          r.except_nodes.join(" ") +
          " " +
          r.except_topics.join(" ") +
          " " +
          exceptions(r),
      ),
    ) || [];
  const sent = data?.incoming.filter((r) => matches(person(r.owner))) || [];
  function reuse(r: Rule) {
    reset();
    edit({
      ...blank,
      edit: r.id,
      public: r.recipients.includes("*"),
      recipients:
        data?.people
          .filter((p) => r.recipients.includes(p.profile))
          .map((p) => p.library) ?? [],
      library_wide: r.whole,
      nodes: r.nodes,
      except_roles: r.except_roles,
      except_nodes: r.except_nodes,
      except_topics: r.except_topics,
      except_layers: r.except_layers,
      except_folders: r.except_folders,
    });
  }
  const remove = (ids: string[]) => submit({ ...blank, remove: ids });
  const revoking = !!plan?.remove.length;
  const back = () => {
    fail("");
    if (review && !revoking) show(undefined);
    else {
      edit(undefined);
      show(undefined);
    }
  };
  return (
    <div className="sharing" ref={surface}>
      {!plan && heading}
      {error && (
        <p className="panelNotice" role="alert">
          {error}
        </p>
      )}
      {!data ? (
        error ? (
          <button className="panelButton" onClick={load}>
            重新载入授权
          </button>
        ) : (
          <PanelState title="正在核对授权…" loading />
        )
      ) : plan ? (
        <fieldset disabled={busy}>
          <PageHeading
            title={
              review
                ? revoking
                  ? "核对撤销范围"
                  : "核对共享范围"
                : plan.edit
                  ? "调整共享"
                  : "新建共享"
            }
            description={
              review
                ? "确认前核对各接收角色的实际可见变化。"
                : "选择接收角色和记忆范围，下一步可预览影响。"
            }
            icon={Share2}
            actions={
              !review && (
                <button onClick={back}>
                  <ArrowLeft />
                  取消
                </button>
              )
            }
          />
          {review ? (
            <div className="shareReview">
              <h3 className="shareReviewTitle">
                {revoking ? "撤销" : "确认"} {review.count} 项只读授权
              </h3>
              {revoking ? (
                plan.remove.map((id) => <p key={id}>{rules.get(id)}</p>)
              ) : (
                <>
                  <p>
                    {plan.public
                      ? "公开给同一工作目录下当前及未来所有正式角色"
                      : data.people
                          .filter((p) => plan.recipients.includes(p.library))
                          .map((p) => person(p.profile))
                          .join("、")}
                  </p>
                  <ScopeList
                    excluded={exclusions(plan)}
                    included={
                      plan.library_wide ? [wholeItem] : plan.nodes.map(item)
                    }
                  />
                  {plan.edit && (
                    <p>确认后将替换这条共享记录，其他记录保持不变。</p>
                  )}
                </>
              )}
              {!!review.unavailable.length && (
                <p role="alert">
                  暂时无法核对 {review.unavailable.join("、")}
                  。公开规则在角色恢复后仍适用。
                </p>
              )}
              {review.changes.map((g, i) => (
                <div className="impact" key={i}>
                  <b>
                    {g.people
                      .map((n) => (n === "*" ? "未来角色" : person(n)))
                      .join("、")}
                  </b>
                  {(
                    [
                      ["新增可见", g.gained],
                      ["不再可见", g.lost],
                      ["其他授权仍可见", Object.keys(g.retained)],
                    ] as const
                  ).map(([label, ids], index) =>
                    ids.length ? (
                      <details
                        className="panelDisclosure"
                        key={label}
                        open={ids.length < 6}
                      >
                        <summary>
                          {label} · {g.counts[index]}
                        </summary>
                        {ids.map((id) => (
                          <p key={id} title={id}>
                            <Kind kind={item(id).kind} /> {title(id)}{" "}
                            {g.retained[id] &&
                              " · 通过 " +
                                g.retained[id]
                                  .map((k) => rules.get(k))
                                  .join("、")}
                          </p>
                        ))}
                      </details>
                    ) : null,
                  )}
                </div>
              ))}
              {!revoking && (
                <>
                  {!review.whole && (
                    <h3>核对已索引内容 · {review.texts.length}</h3>
                  )}
                  {!review.whole && review.texts.length === 0 && (
                    <p>
                      当前没有符合条件的记忆。以后符合条件的内容仍会自动共享。
                    </p>
                  )}
                  {review.texts.map((n) => (
                    <Original
                      key={n.id}
                      node={n}
                      role={role}
                      revision={review.revision}
                    />
                  ))}
                  <p className="reviewBox">
                    对方会看到记忆原文。以后修改这些内容，或向已分享的主题添加记忆，对方也会看到。所选排除项只用于这次授权。
                  </p>
                </>
              )}
              <p>已交付的内容无法收回。</p>
              <div className="selectionActions shareReviewActions">
                <button onClick={back}>
                  <ArrowLeft /> {revoking ? "取消" : "返回修改"}
                </button>
                <button
                  className={revoking ? "dangerAction" : "primary"}
                  onClick={() => submit(plan, review.token)}
                >
                  {revoking ? "确认撤销" : "确认共享"}
                </button>
              </div>
            </div>
          ) : (
            <>
              <Compose
                people={data.people}
                nodes={nodes}
                plan={plan}
                set={edit}
              />
              <div className="selectionActions">
                <small>
                  {plan.public ? "公开" : plan.recipients.length + " 个角色"} ·{" "}
                  {plan.library_wide ? "整库" : plan.nodes.length + " 项"}
                  {exceptions(plan) && " · 有排除项"}
                </small>
                <button
                  className="primary"
                  disabled={
                    (!plan.public && !plan.recipients.length) ||
                    (!plan.library_wide && !plan.nodes.length)
                  }
                  onClick={() => submit(plan)}
                >
                  预览范围
                </button>
              </div>
            </>
          )}
        </fieldset>
      ) : (
        <>
          <div className="settingsBar">
            <div className="shareModes" role="group" aria-label="授权方向">
              {["我分享给谁", "谁分享给我"].map((s, i) => (
                <button
                  key={s}
                  disabled={busy}
                  aria-pressed={incoming === !!i}
                  onClick={() => {
                    direction(!!i);
                    find("");
                    pick([]);
                    expand("");
                  }}
                >
                  {i ? <ArrowDownLeft /> : <ArrowUpRight />}
                  {s}
                  <span className="modeCount">
                    {i ? data.incoming.length : data.rows.length}
                  </span>
                </button>
              ))}
            </div>
            <div className="shareTools">
              <button disabled={busy} title="刷新授权" onClick={load}>
                <RefreshCw />
                刷新
              </button>
              {!incoming && (
                <button
                  disabled={busy}
                  className="primary"
                  onClick={() => {
                    reset();
                    edit(blank);
                  }}
                >
                  <Plus />
                  新建共享
                </button>
              )}
            </div>
          </div>
          <div className="ledgerBox">
            <div className="shareTools ledgerTools">
              <SearchInput
                className="shareSearch"
                label="筛选授权"
                placeholder={
                  incoming ? "搜索来源角色" : "搜索角色、记忆或排除项"
                }
                value={query}
                onValueChange={find}
              />
              <div className="grow" />
              {!incoming && (
                <button
                  className="revokeBatch"
                  disabled={busy || !selected.length}
                  onClick={() => remove(selected)}
                >
                  <Undo2 />
                  撤销所选{selected.length ? " · " + selected.length : ""}
                </button>
              )}
            </div>
            <div className="shareScroll ledger">
              <table>
                <thead>
                  <tr>
                    {incoming ? (
                      <>
                        <th>来源角色</th>
                        <th>权限</th>
                        <th>实际可见</th>
                        <th>操作</th>
                      </>
                    ) : (
                      <>
                        <th>
                          <All
                            ids={rows.map((r) => r.id)}
                            value={selected}
                            set={pick}
                            label="全选授权"
                          />
                        </th>
                        <th>接收角色</th>
                        <th>共享范围</th>
                        <th>排除</th>
                        <th>本项可见</th>
                        <th>操作</th>
                      </>
                    )}
                  </tr>
                </thead>
                <tbody>
                  {incoming
                    ? sent.map((r) => (
                        <Fragment key={r.id}>
                          <tr>
                            <td>
                              <b>{person(r.owner)}</b>
                            </td>
                            <td>
                              <span className="scopeTag">只读</span>
                            </td>
                            <td>{r.reason || r.count + " 条"}</td>
                            <td>
                              <Inspect
                                active={open === r.id}
                                toggle={() => expand(open === r.id ? "" : r.id)}
                              />
                            </td>
                          </tr>
                          {open === r.id && (
                            <tr className="scopeDetail">
                              <td colSpan={4}>
                                <ScopeList
                                  read={(id) => read(id, r.owner_key)}
                                  included={
                                    r.whole
                                      ? [
                                          {
                                            kind: "整库",
                                            name: "整库授权",
                                            note:
                                              "按来源方的排除规则生效，当前可见 " +
                                              r.count +
                                              " 条",
                                          },
                                        ]
                                      : r.nodes.map((n) => ({
                                          id: n.id,
                                          kind: kindOf(n.layer),
                                          name: n.title,
                                        }))
                                  }
                                />
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      ))
                    : rows.map((r) => (
                        <Fragment key={r.id}>
                          <tr data-picked={selected.includes(r.id)}>
                            <td>
                              <input
                                type="checkbox"
                                aria-label={
                                  "选择授权 " + audience(r) + " " + scope(r)
                                }
                                checked={selected.includes(r.id)}
                                onChange={() => pick(toggle(selected, r.id))}
                              />
                            </td>
                            <td>
                              <b>
                                {r.recipients.includes("*") && <Globe />}
                                {audience(r)}
                              </b>
                            </td>
                            <td title={scope(r)} className="clip">
                              {scopeSummary(r)}
                            </td>
                            <td className="clip" title={exceptions(r)}>
                              {exceptions(r) ? (
                                <span className="excludedSummary">
                                  排除 · {exceptions(r)}
                                </span>
                              ) : (
                                "—"
                              )}
                            </td>
                            <td>
                              {r.reason || (
                                <span className="scopeTag">{r.count} 条</span>
                              )}
                            </td>
                            <td>
                              <div className="shareTools">
                                <Inspect
                                  active={open === r.id}
                                  toggle={() =>
                                    expand(open === r.id ? "" : r.id)
                                  }
                                />
                                <button
                                  disabled={busy || !!r.reason}
                                  onClick={() => reuse(r)}
                                >
                                  <SlidersHorizontal />
                                  调整
                                </button>
                                <button
                                  className="revokeOne"
                                  disabled={busy}
                                  onClick={() => remove([r.id])}
                                >
                                  <Undo2 />
                                  撤销
                                </button>
                              </div>
                            </td>
                          </tr>
                          {open === r.id && (
                            <tr className="scopeDetail">
                              <td colSpan={6}>
                                <ScopeList
                                  read={read}
                                  excluded={exclusions(r)}
                                  included={
                                    r.whole
                                      ? [wholeItem]
                                      : r.members
                                          .map(item)
                                          .sort(
                                            (a, b) =>
                                              Number(b.kind === "主题") -
                                                Number(a.kind === "主题") ||
                                              a.name.localeCompare(
                                                b.name,
                                                "zh",
                                              ),
                                          )
                                  }
                                />
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      ))}
                </tbody>
              </table>
            </div>
            {!(incoming ? sent : rows).length && (
              <PanelState
                title={query ? "没有匹配的授权" : "当前未共享"}
                icon={Share2}
              >
                {query
                  ? "可换个词筛选。"
                  : incoming
                    ? "收到其他角色的只读授权后会显示在这里。"
                    : "可从「新建共享」选择接收角色和记忆。"}
              </PanelState>
            )}
          </div>
          {incoming && (
            <small>
              仅来源角色可以修改授权。每次共享单列一条，同一条记录内的记忆去重计数。
            </small>
          )}
        </>
      )}
    </div>
  );
}

function Inspect({ active, toggle }: { active: boolean; toggle: () => void }) {
  return (
    <button aria-expanded={active} onClick={toggle}>
      {active ? <ChevronUp /> : <Eye />}
      {active ? "收起" : "查看"}
    </button>
  );
}
