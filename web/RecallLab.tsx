import { useEffect, useState, type FormEvent } from "react";
import { Kind, ReadButton, kindOf } from "./Kind";
import { ChevronLeft, ChevronRight, Radar, SearchX } from "lucide-react";
import { api, binding, states, type Role, type Row } from "./data";
import { Disclosure, PageHeading, PanelState, SearchInput } from "./PanelUI";

const fields: Record<string, string> = {
  title: "标题",
  keywords: "关键词",
  summary_snapshot_headings: "摘要、态势或小节标题",
  body: "正文",
};
const factors: Record<string, string> = {
  importance: "重要度",
  lifecycle: "生命周期",
  recency: "时效",
  opening: "精读",
  policy: "模块自定义权重",
  evolution: "旧版本降权",
};
const parts: Record<string, string> = {
  query: "查询",
  exact: "标题、关键词或词条精确匹配",
  file: "当前文件",
  context: "上下文",
};
const intents = { auto: "自动", current: "优先当前", history: "查找历史" };
type Match = {
  term: string;
  broad?: boolean;
  fields?: string[];
  cosine?: number;
};
type Explanation = {
  query?: Match;
  context?: Match;
  parent_match: boolean;
  parts: Record<string, number>;
  factors: Record<string, number>;
  score_rank: number;
  rank: number;
  successors: string[];
};
type Ranking = {
  total: number;
  eligible: number;
  matched: number;
  intent: keyof typeof intents;
  offset: number;
  limit: number;
};
const number = (n: number) => Number(n.toPrecision(4)).toString();
function Reasons({
  detail: d,
  intent,
}: {
  detail: Explanation;
  intent: keyof typeof intents;
}) {
  const base = Object.values(d.parts).reduce((a, b) => a + b, 0);
  return (
    <Disclosure className="reasons" label="排序依据">
      {(
        [
          ["查询", d.query],
          ["上下文", d.context],
        ] as const
      ).map(
        ([label, m]) =>
          m && (
            <p key={label}>
              {label}「{m.term}」
              {m.cosine == null
                ? "命中" + m.fields?.map((f) => fields[f]).join("、")
                : " · 余弦相似度 " + number(m.cosine)}
              {m.broad && " · 放宽为任一词匹配"}
            </p>
          ),
      )}
      {d.parent_match && <p>上下文命中所属主题标题，已计入上下文分。</p>}
      <div className="scoreLine">
        <b>基础分 {number(base)}</b>
        <span>
          {Object.entries(d.parts)
            .filter(([, v]) => v > 0)
            .map(([k, v]) => parts[k] + " " + number(v))
            .join(" ＋ ") || "0"}
        </span>
      </div>
      {Object.values(d.factors).some((v) => v !== 1) && (
        <div className="scoreLine">
          <b>生效权重</b>
          <span>
            {Object.entries(d.factors)
              .filter(([, v]) => v !== 1)
              .map(([k, v]) => (
                <span key={k}>
                  {factors[k]} ×{number(v)}
                </span>
              ))}
          </span>
        </div>
      )}
      {intent === "auto" && d.successors.length > 0 && (
        <p>另有 {d.successors.length} 个后续版本命中，本条降低权重。</p>
      )}
      {intent === "current" &&
        (d.score_rank !== d.rank || d.successors.length > 0) && (
          <p>
            版本关系 · 后续版本优先。按分数第 {d.score_rank}，调整后第 {d.rank}
            。
          </p>
        )}
      <small>
        查询取最佳匹配的 80%，上下文取
        20%。基础分依次乘以权重，最终得分保留两位小数。
      </small>
    </Disclosure>
  );
}
type Hit = {
  explanation?: Explanation;
  id: string;
  title: string;
  summary: string;
  score: number;
  layer: string;
  status: keyof typeof states;
};
type Group = {
  guide?: string;
  catalog?: {
    id: string;
    title: string;
    summary?: string;
    is_virtual?: boolean;
    topic?: boolean;
    topics?: string[];
    status?: string;
    date?: string;
    hint?: string;
  }[];
  ranking?: Ranking;
  owner?: string;
  owner_name?: string;
  status?: string;
  hits?: Hit[];
  topic_overviews?: {
    id: string;
    title: string;
    summary: string;
    snapshot: string;
    is_virtual: boolean;
  }[];
  next_offset?: number | null;
  next?: { vector_page?: string };
};
type Result = Group & {
  method?: string;
  date_filter?: string;
  vector_page?: string;
  vector_notice?: string;
  shared?: Group[];
  shared_paging?: string;
};
type Props = {
  role: Role;
  nodes: Row[];
  read: (id: string, owner?: string) => void;
};
type Query = {
  mode: string;
  args: {
    top_k: number;
    scope: string;
    owner: string | null;
    [key: string]: unknown;
  };
};

export function RecallLab({ role, nodes, read }: Props) {
  const [result, set] = useState<Result>();
  const [submitted, remember] = useState<Query>();
  const [offsets, setOffsets] = useState<Record<string, number>>({});
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  const [stale, mark] = useState(false);
  const [mode, select] = useState("keyword");
  const [scope, setScope] = useState("all");
  const [query, setQuery] = useState("");
  const [owner, setOwner] = useState("");
  const [more, setMore] = useState(false);
  const [sources, setSources] = useState<{ key: string; name: string }[]>([]);
  const [sourceError, setSourceError] = useState("");
  const [topics, setTopics] = useState<{ id: string; title: string }[]>([]);
  const [topicIds, pickTopics] = useState<string[]>([]);
  const [folder, setFolder] = useState("");
  const browse = mode === "browse";
  const vector = mode === "vector";

  useEffect(() => {
    if (!more || role.environment !== "profiles") return;
    const abort = new AbortController();
    setSourceError("");
    api<{
      incoming: { owner: string; owner_key?: string; reason?: string }[];
      people: { profile: string; name: string }[];
    }>("sharing", binding(role), abort.signal)
      .then(({ incoming, people }) => {
        const names = new Map(people.map((role) => [role.profile, role.name]));
        const available = new Map<string, string>();
        for (const row of incoming) {
          if (row.owner_key)
            available.set(row.owner_key, names.get(row.owner) || row.owner);
        }
        setSources([...available].map(([key, name]) => ({ key, name })));
      })
      .catch((e) => {
        if (!abort.signal.aborted) setSourceError(e.message);
      });
    return () => abort.abort();
  }, [role, more]);

  useEffect(() => {
    setTopics([]);
    if (!owner) return;
    const abort = new AbortController();
    api<Result>(
      "browse",
      {
        ...binding(role),
        arguments: { scope: "shared", owner, topics_only: true, top_k: 300 },
      },
      abort.signal,
    )
      .then((result) => {
        if (!abort.signal.aborted) setTopics(result.shared?.[0]?.catalog || []);
      })
      .catch(() => {});
    return () => abort.abort();
  }, [role, owner]);

  const localTopics = nodes.filter((n) => n.layer === "L_topic");
  const folders = [
    ...new Set(nodes.map((node) => node.path.split("/")[0])),
  ].sort();
  const availableTopics = owner
    ? topics
    : scope === "shared"
      ? []
      : localTopics;
  const topicOptions = [...availableTopics].sort((a, b) =>
    a.title.localeCompare(b.title, "zh-CN"),
  );

  function changed() {
    if (result) mark(true);
    fail("");
  }
  async function request(query: Query, group?: Group, offset = 0) {
    if (busy) return;
    const arguments_ = group
      ? {
          ...query.args,
          scope: group.owner ? "shared" : "self",
          owner: group.owner ?? null,
          offset,
          ...(query.mode === "vector" && offset
            ? {
                vector_page: group.next?.vector_page ?? result?.vector_page,
              }
            : {}),
        }
      : { ...query.args, offset: 0 };
    wait(true);
    fail("");
    try {
      const response = await api<Result>(
        query.mode === "browse" ? "browse" : "recall",
        {
          ...binding(role),
          arguments: arguments_,
        },
      );
      if (!group) {
        set(response);
        remember(query);
        setOffsets({});
        mark(false);
      } else if (group.owner) {
        const next = response.shared?.[0];
        if (!next?.owner) throw Error("这个共享来源暂不可用。");
        set(
          (old) =>
            old && {
              ...old,
              shared: old.shared?.map((row) =>
                row.owner === group.owner ? next : row,
              ),
            },
        );
        setOffsets((old) => ({ ...old, [group.owner!]: offset }));
      } else {
        set((old) => ({ ...response, shared: old?.shared }));
        setOffsets((old) => ({ ...old, self: offset }));
      }
    } catch (e) {
      fail((e as Error).message);
    } finally {
      wait(false);
    }
  }
  function run(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const value = (name: string) => String(f.get(name) || "").trim();
    const lines = (name: string) =>
      value(name)
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean);
    const queries = [query.trim(), ...lines("additional")].filter(Boolean);
    if (!browse && !queries.length) {
      fail("请输入想查的内容。");
      return;
    }
    void request({
      mode,
      args: {
        ...(browse
          ? {
              topics_only: value("topics_only")
                ? value("topics_only") === "true"
                : undefined,
            }
          : {
              method: mode,
              queries,
              context_hints: lines("context_hints"),
              active_files: lines("active_files"),
              intent: value("intent"),
            }),
        topics: topicIds.length ? topicIds : undefined,
        folder: folder || undefined,
        date_from: value("date_from") || undefined,
        date_to: value("date_to") || undefined,
        status: f.has("status") ? f.getAll("status") : undefined,
        top_k: Number(value("top_k")),
        scope: vector ? "self" : scope,
        owner: vector || scope === "self" ? null : owner || null,
      },
    });
  }
  const local =
    submitted && submitted.args.scope !== "shared" && !submitted.args.owner;
  const groups = result
    ? [...(local ? [result] : []), ...(result.shared || [])]
    : [];
  return (
    <section className="trial" aria-label="召回测试">
      <PageHeading
        title="召回测试"
        icon={Radar}
        description="试查一句话，看看会找到哪些记忆。试查不会计入使用记录。"
      />
      <form onSubmit={run} onChange={changed}>
        <fieldset disabled={busy}>
          <div className="trialRow trialControls">
            <label>
              查找方式
              <select
                aria-label="查找方式"
                value={mode}
                onChange={(e) => {
                  const next = e.target.value;
                  select(next);
                  setScope(next === "vector" ? "self" : "all");
                  setOwner("");
                  setFolder("");
                  pickTopics([]);
                }}
              >
                <option value="keyword">关键词</option>
                <option value="vector">语义搜索·向量</option>
                <option value="browse">浏览目录</option>
              </select>
            </label>
            <label>
              范围
              <select
                name="scope"
                aria-label="范围"
                value={scope}
                disabled={vector}
                onChange={(e) => {
                  setScope(e.target.value);
                  setOwner("");
                  pickTopics([]);
                  setFolder("");
                }}
              >
                <option value="all">本库与共享</option>
                <option value="self">仅本库</option>
                <option value="shared">仅共享</option>
              </select>
            </label>
            {browse && (
              <label>
                目录范围
                <select aria-label="目录范围" name="topics_only">
                  <option value="">自动</option>
                  <option value="false">包含单篇记忆</option>
                  <option value="true">只列主题</option>
                </select>
              </label>
            )}
          </div>
          <div className="trialQuery">
            {!browse && (
              <SearchInput
                name="query"
                label="查询词"
                placeholder="输入想查的内容"
                value={query}
                onValueChange={(value) => {
                  setQuery(value);
                  changed();
                }}
              />
            )}
            <button className="primary" type="submit">
              <Radar />
              {busy ? "正在查找…" : "运行召回"}
            </button>
          </div>
          <details
            className="panelDisclosure"
            onToggle={(e) => setMore(e.currentTarget.open)}
          >
            <summary>更多条件</summary>
            <div className="trialGrid">
              {!vector &&
                role.environment === "profiles" &&
                scope !== "self" && (
                  <label>
                    共享来源
                    <select
                      aria-label="共享来源"
                      value={owner}
                      onChange={(e) => {
                        setOwner(e.target.value);
                        pickTopics([]);
                        setFolder("");
                      }}
                    >
                      <option value="">所有符合范围的来源</option>
                      {sources.map((source) => (
                        <option key={source.key} value={source.key}>
                          {source.name}
                        </option>
                      ))}
                    </select>
                    {sourceError && <small>{sourceError}</small>}
                  </label>
                )}
              {topicOptions.length > 0 && (
                <fieldset className="trialTopics">
                  <legend>所属主题（可多选）</legend>
                  <div>
                    {topicOptions.map((topic) => (
                      <label key={topic.id}>
                        <input
                          type="checkbox"
                          checked={topicIds.includes(topic.id)}
                          onChange={(e) =>
                            pickTopics((old) =>
                              e.target.checked
                                ? [...old, topic.id]
                                : old.filter((id) => id !== topic.id),
                            )
                          }
                        />
                        {topic.title || topic.id}
                      </label>
                    ))}
                  </div>
                </fieldset>
              )}
              {!owner && scope !== "shared" && (
                <label>
                  文件夹
                  <select
                    aria-label="文件夹"
                    value={folder}
                    onChange={(e) => setFolder(e.target.value)}
                  >
                    <option value="">所有文件夹</option>
                    {folders.map((name) => (
                      <option key={name} value={name}>
                        {(
                          {
                            "00_Topics": "主题",
                            "02_Notes": "笔记",
                            "03_Journal": "日记",
                          } as Record<string, string>
                        )[name] || name}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <label>
                事件起日 <input type="date" name="date_from" />
              </label>
              <label>
                事件止日 <input type="date" name="date_to" />
              </label>
              <fieldset>
                <legend>状态（不选即全部）</legend>
                {Object.entries(states).map(([value, label]) => (
                  <label key={value}>
                    <input type="checkbox" name="status" value={value} />
                    {label}
                  </label>
                ))}
              </fieldset>
            </div>
            <Disclosure label="高级诊断条件">
              <div className="trialGrid">
                {!browse && (
                  <>
                    {(
                      [
                        ["additional", "其他问法", "每行一种问法"],
                        ["context_hints", "上下文线索", "每行一条"],
                        ["active_files", "当前文件", "每行一个笔记路径"],
                      ] as const
                    ).map(([key, label, hint]) => (
                      <label key={key}>
                        {label}
                        <textarea name={key} rows={2} placeholder={hint} />
                      </label>
                    ))}
                    <label>
                      查找偏好
                      <select name="intent">
                        {Object.entries(intents).map(([value, label]) => (
                          <option key={value} value={value}>
                            {label}
                          </option>
                        ))}
                      </select>
                    </label>
                  </>
                )}
                <label>
                  每页条数
                  <input
                    name="top_k"
                    type="number"
                    min="1"
                    required
                    key={mode}
                    defaultValue={browse ? 100 : 8}
                  />
                </label>
              </div>
            </Disclosure>
          </details>
        </fieldset>
      </form>
      {busy && <PanelState title="正在查找记忆…" loading />}
      {error && (
        <p className="panelNotice" role="alert">
          {error}
        </p>
      )}
      {result && submitted && (
        <div aria-live="polite">
          {stale && (
            <p className="panelNotice">条件已修改，以下仍是上一次的结果。</p>
          )}
          {result.date_filter && <p>{result.date_filter}</p>}
          {result.vector_notice && <p>{result.vector_notice}</p>}
          {groups.map((group, i) => {
            const offset = offsets[group.owner || "self"] || 0;
            const size = submitted.args.top_k;
            return (
              <Results
                key={group.owner || i}
                group={group}
                read={read}
                offset={offset}
                size={size}
                page={(next) => request(submitted, group, next)}
                busy={busy || stale}
              />
            );
          })}
          {!groups.length && (
            <PanelState title="没有可查询的共享来源" icon={SearchX} />
          )}
          <Disclosure label="开发者诊断信息">
            {submitted.mode === "browse" && result.guide && (
              <p>{result.guide}</p>
            )}
            <pre className="panelCode">{JSON.stringify(result, null, 2)}</pre>
          </Disclosure>
        </div>
      )}
    </section>
  );
}
function Results({
  group: g,
  read,
  offset,
  size,
  page,
  busy,
}: {
  group: Group;
  read: Props["read"];
  offset: number;
  size: number;
  page: (offset: number) => void;
  busy: boolean;
}) {
  if (g.status === "unavailable") return <p>共享来源暂不可用。</p>;
  const count = g.catalog?.length ?? g.hits?.length ?? 0;
  return (
    <section className="hits">
      <h2>
        {!g.owner ? "本库" : (g.owner_name || "共享来源") + " · 共享只读"} ·
        本页 {count} 条
      </h2>
      {count === 0 && (
        <PanelState title="本页没有结果" icon={SearchX}>
          可以换一个查询词，或放宽筛选范围。
        </PanelState>
      )}
      {g.catalog?.map((h) => (
        <div className="hit" key={h.id}>
          <div>
            <b>{h.title || h.id}</b>
            <small>
              {[
                h.topic && "主题",
                h.date,
                h.status &&
                  (states[h.status as keyof typeof states] ?? h.status),
                h.is_virtual && "待补建主题",
              ]
                .filter(Boolean)
                .join(" · ")}
            </small>
            {h.summary && <p>{h.summary}</p>}
          </div>
          {!h.is_virtual && (
            <ReadButton title={h.title} onClick={() => read(h.id, g.owner)} />
          )}
        </div>
      ))}
      {g.status === "partial" && <p>此来源有部分内容暂不可用。</p>}
      {g.hits?.map((h, i) => (
        <div className="hit" key={h.id}>
          <div>
            <b>
              {offset + i + 1}. {h.title || h.id}
            </b>
            <small>
              <Kind kind={kindOf(h.layer)} /> {states[h.status]}
            </small>
            {h.summary && <p>{h.summary}</p>}
            {h.explanation?.query?.fields?.length ? (
              <span className="panelPill">
                {h.explanation.query.fields
                  .map((field) => fields[field] || field)
                  .join("、")}
                命中
              </span>
            ) : h.explanation?.query?.cosine != null ? (
              <span className="panelPill">内容相近</span>
            ) : null}
            {h.explanation && g.ranking && (
              <Reasons detail={h.explanation} intent={g.ranking.intent} />
            )}
          </div>
          <ReadButton title={h.title} onClick={() => read(h.id, g.owner)} />
        </div>
      ))}
      {!!g.topic_overviews?.length && (
        <Disclosure label={"关联主题 · " + g.topic_overviews.length}>
          {g.topic_overviews.map((t) => (
            <div key={t.id} className="hit">
              <div>
                <b>{t.title}</b>
                {t.is_virtual && <small>待补建主题</small>}
                {t.summary && <p>{t.summary}</p>}
                {t.snapshot && <p>{t.snapshot}</p>}
              </div>
              {!t.is_virtual && (
                <ReadButton
                  title={t.title}
                  onClick={() => read(t.id, g.owner)}
                />
              )}
            </div>
          ))}
        </Disclosure>
      )}
      {(offset > 0 || g.next_offset != null) && (
        <div className="panelPagination" aria-label="结果翻页">
          <button
            type="button"
            className="panelButton"
            disabled={busy || !offset}
            onClick={() => page(Math.max(0, offset - size))}
          >
            <ChevronLeft /> 上一页
          </button>
          <small>第 {Math.floor(offset / size) + 1} 页</small>
          <button
            type="button"
            className="panelButton"
            disabled={busy || g.next_offset == null}
            onClick={() => g.next_offset != null && page(g.next_offset)}
          >
            下一页 <ChevronRight />
          </button>
        </div>
      )}
    </section>
  );
}
