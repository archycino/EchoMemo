import { memo, useState, useEffect } from "react";
import { Disclosure, KeywordField, Modal, PanelState } from "./PanelUI";
import Markdown from "react-markdown";
import gfm from "remark-gfm";
import {
  ArrowLeft,
  ArrowUpRight,
  Layers,
  Plus,
  Minus,
  Folder,
  LockKeyhole,
  Search,
  X,
} from "lucide-react";
import {
  api,
  binding,
  keywordTags,
  type Role,
  states,
  pins,
  type Doc,
  type View,
  relationFields,
} from "./data";
import { Dot, Pin } from "./Tree";
import { wikiMarkup, type WikiContext } from "./WikiLinks";

export const Body = memo(function Body({
  text,
  title,
  wiki,
}: {
  text: string;
  title?: string;
  wiki?: WikiContext;
}) {
  const first = text.match(/^\s*#\s+([^\n]+)\n?/);
  const source =
    first && first[1].trim() === title ? text.slice(first[0].length) : text;
  return (
    <article>
      <Markdown
        remarkPlugins={wiki ? [gfm, [wikiMarkup, wiki]] : [gfm]}
        skipHtml
        components={{
          img: ({ alt }) => (
            <span
              className="memoryImagePlaceholder"
              title="为保护隐私，外部图片不会自动加载。"
            >
              {alt ? "图片 · " + alt : "外部图片"}
            </span>
          ),
          a: ({ href, children, node }) => {
            const { echoMemory, echoNote, echoWiki } = node?.properties ?? {};
            if (typeof echoMemory === "string" && wiki?.open)
              return (
                <a
                  href={"#memory=" + encodeURIComponent(echoMemory)}
                  onClick={(event) => {
                    event.preventDefault();
                    wiki.open?.(echoMemory);
                  }}
                >
                  {children}
                </a>
              );
            if (typeof echoNote === "string")
              return (
                <a href={echoNote} title="在 Obsidian 中打开">
                  {children}
                </a>
              );
            if (typeof echoWiki === "string")
              return (
                <span className="unresolvedWiki" title={echoWiki}>
                  {children}
                </span>
              );
            return href && /^https?:\/\//i.test(href) ? (
              <a href={href} target="_blank" rel="noreferrer">
                {children}
              </a>
            ) : (
              <span>{children}</span>
            );
          },
        }}
      >
        {source}
      </Markdown>
    </article>
  );
});
export const relations = {
  updates: relationFields.updates,
  updated_by: "后续更新",
  extends: relationFields.extends,
  extended_by: "后续补充",
  caused_by: relationFields.caused_by,
  causes: "导致",
  succeeds_topic: relationFields.succeeds_topic,
  succeeded_by_topic: "已由其承接",
  derives: relationFields.derives,
  derived_from: "被用作依据",
  wikilinks: "文中链接",
  linked_from: "被引用",
};
type Reading = Pick<
  Doc,
  | keyof typeof relations
  | "id"
  | "title"
  | "summary"
  | "body"
  | "layer"
  | "date"
  | "group"
  | "keywords"
  | "glossary_terms"
  | "evolution"
> &
  Partial<
    Pick<Doc, "module_label" | "rel_path" | "wiki_targets" | "note_refs">
  > & {
    children?: { id: string; title: string }[];
  };
export function SharedReader({
  role,
  owner,
  id,
  open,
  back,
}: {
  role: Role;
  owner: string;
  id: string;
  open: (id: string) => void;
  back: () => void;
}) {
  const [doc, set] = useState<Reading & { owner_name: string }>(),
    [error, fail] = useState("");
  useEffect(() => {
    const c = new AbortController();
    set(undefined);
    fail("");
    api<Reading & { owner_name: string }>(
      "sharing/read",
      { ...binding(role), owner, node: id },
      c.signal,
    )
      .then((v) => {
        if (!c.signal.aborted) set(v);
      })
      .catch((e) => {
        if (!c.signal.aborted) fail(e.message);
      });
    return () => c.abort();
  }, [role, owner, id]);
  return (
    <div className="layout">
      <main>
        <div className="toolbar">
          <button className="panelButton" onClick={back}>
            <ArrowLeft /> 返回
          </button>
          <strong className="panelPill" data-tone="active">
            <LockKeyhole /> 共享只读
          </strong>
          {doc && <span>来自 {doc.owner_name}</span>}
        </div>
        <div className="scroll">
          {doc ? (
            <Reader doc={doc} open={open} />
          ) : (
            <div className="paper">
              <PanelState
                title={error ? "无法打开共享记忆" : "正在读取共享记忆…"}
                error={!!error}
                loading={!error}
              >
                {error && (
                  <>
                    {error}
                    <button className="panelButton" onClick={back}>
                      返回上一页
                    </button>
                  </>
                )}
              </PanelState>
            </div>
          )}
        </div>
      </main>
    </div>
  );
}
function Relations({
  doc,
  open,
}: {
  doc: Reading;
  open: (id: string) => void;
}) {
  const groups = Object.entries(relations)
    .map(([key, label]) => ({
      label,
      items: doc[key as keyof typeof relations],
    }))
    .filter((g) => g.items.length);
  const { warnings, latest_candidates } = doc.evolution;
  if (!groups.length && !warnings.length) return null;
  return (
    <section className="relations">
      <h2>记忆脉络</h2>
      {warnings.includes("branching") && (
        <p className="warning">有多条最新分支，请结合原文核对。</p>
      )}
      {warnings.includes("cycle") && (
        <p className="warning">更新关系存在循环，请核对原文。</p>
      )}
      {latest_candidates.length > 0 && (
        <div>
          <small>最新候选</small>
          {latest_candidates.map((n) => (
            <button key={n.id} onClick={() => open(n.id)}>
              {n.title || n.id}
              <ArrowUpRight />
            </button>
          ))}
        </div>
      )}
      {groups.map((g) => (
        <div key={g.label}>
          <small>{g.label}</small>
          {g.items.map((n) =>
            n.exists ? (
              <button key={n.id} title={n.id} onClick={() => open(n.id)}>
                {n.title || n.id}
                <ArrowUpRight />
              </button>
            ) : (
              <small key={n.id}>{n.id} · 未找到</small>
            ),
          )}
        </div>
      ))}
    </section>
  );
}
export function Reader({
  doc: d,
  view,
  open,
}: {
  doc: Reading;
  view?: View;
  open: (id: string) => void;
}) {
  const topic = d.layer === "L_topic";
  const tags = keywordTags(d);
  const wiki = { targets: d.wiki_targets, notes: d.note_refs, open };
  const ids = new Set(
    view?.links.filter((pair) => pair[1] === d.id).map((pair) => pair[0]),
  );
  const related = topic
    ? view
      ? view.nodes.filter((n) => ids.has(n.id))
      : (d.children ?? [])
    : [];
  return (
    <div className="paper">
      <section className={topic ? "hero" : "heading"}>
        <small>
          {topic ? (
            <>
              <Layers />
              {d.group || "未分组"} · {d.module_label || "主题"}
            </>
          ) : (
            d.date || d.rel_path?.split("/").slice(0, -1).join(" / ") || "记忆"
          )}
        </small>
        <h1>{d.title}</h1>
        {d.summary && (
          <div className="summaryText">
            <small>摘要</small>
            <Body text={d.summary} wiki={wiki} />
          </div>
        )}
        {tags.length > 0 && (
          <div className="keyTerms" aria-label="关键词">
            {tags.map(({ text, wake }) => (
              <span
                key={text}
                className={wake ? "wakeWord" : undefined}
                title={wake ? "唤醒时展示" : undefined}
                aria-label={wake ? text + "，唤醒时展示" : undefined}
              >
                #{text}
              </span>
            ))}
          </div>
        )}
        {topic && related.length > 0 && (
          <div className="related">
            <small>挂载记忆</small>
            {related.map((n) => (
              <button key={n.id} onClick={() => open(n.id)}>
                {n.title}
                <ArrowUpRight />
              </button>
            ))}
          </div>
        )}
      </section>
      <Body text={withoutLead(d)} wiki={wiki} />
      <Relations doc={d} open={open} />
    </div>
  );
}

// Suppress only a verbatim opening paragraph already displayed as the summary.
function withoutLead(d: Reading) {
  const first = d.body.match(/^\s*#\s+([^\n]+)\n?/);
  const text =
    first && first[1].trim() === d.title
      ? d.body.slice(first[0].length)
      : d.body;
  const lead = text.trimStart().split(/\r?\n\s*\r?\n/, 1)[0];
  return lead && lead === d.summary && !/^[#>*_\x60|\[!-]/.test(lead)
    ? text.trimStart().slice(lead.length)
    : text;
}
type EditFields = { doc: Doc; change: (patch: Partial<Doc>) => void };
export function EditorialFields({
  doc: d,
  change,
  disabled,
}: EditFields & { disabled: boolean }) {
  return (
    <fieldset className="editorHead" disabled={disabled}>
      <input
        aria-label="标题"
        title={`修改标题会保留原文件路径 ${d.rel_path}`}
        placeholder="标题"
        value={d.title}
        onChange={(e) => change({ title: e.target.value })}
      />
      <label>
        <span>摘要</span>
        <textarea
          rows={2}
          aria-label="摘要"
          required
          placeholder="简述主要内容和适用情境"
          value={d.summary}
          onChange={(e) => change({ summary: e.target.value })}
        />
      </label>
      <KeywordField value={d} change={change} />
    </fieldset>
  );
}
function Affiliations({
  doc,
  disabled,
  view,
  open,
  change,
  createTopic,
}: EditFields & {
  disabled: boolean;
  view: View;
  open: (id: string) => void;
  createTopic: () => void;
}) {
  const group = doc.layer === "L_topic";
  const [adding, show] = useState(false),
    [query, search] = useState(""),
    [remove, ask] = useState<string>();
  const topics = view.nodes.filter((n) => n.layer === "L_topic");
  const names = new Map(topics.map((t) => [t.id, t.title]));
  const ids = group ? (doc.group ? [doc.group] : []) : doc.topic_ids;
  const title = (id: string) =>
    group ? id : names.get(id) || id + " · 虚拟主题";
  const options = group
    ? Array.from(new Set(topics.map((t) => t.group).filter(Boolean))).sort(
        (a, b) => a.localeCompare(b, "zh"),
      )
    : topics.map((t) => t.id);
  const term = query.trim(),
    matches = options.filter(
      (id) =>
        !ids.includes(id) &&
        (title(id) + " " + id).toLowerCase().includes(term.toLowerCase()),
    );
  function choose(id: string) {
    change(group ? { group: id } : { topic_ids: [...ids, id] });
    show(false);
    search("");
  }
  return (
    <>
      <h3>{group ? "分组" : "所属主题"}</h3>
      <div className="chips">
        {ids.map((id) => (
          <span key={id} className="chip">
            {group || names.has(id) ? (
              <button
                className={group ? "groupLink" : "parentLink"}
                title={group ? "更换分组" : id}
                onClick={() => (group ? show(!adding) : open(id))}
                disabled={group && disabled}
              >
                {group ? <Folder /> : <Layers />}
                {title(id)}
              </button>
            ) : (
              <span className="parentLink" title="虚拟主题暂无原文">
                <Layers />
                {title(id)}
              </span>
            )}
            <button
              className="minus"
              aria-label={"移出" + title(id)}
              title={"移出" + title(id)}
              onClick={() => ask(id)}
              disabled={disabled}
            >
              <Minus />
            </button>
          </span>
        ))}
        <button
          className="addChip"
          aria-expanded={adding}
          aria-label={group ? "选择或新建分组" : "添加主题"}
          title={group ? "选择或新建分组" : "添加主题"}
          disabled={disabled}
          onClick={() => {
            show(!adding);
            search("");
          }}
        >
          <Plus />
        </button>
      </div>
      {adding && !disabled && (
        <div
          className="chipPicker"
          role="group"
          aria-label={group ? "选择分组" : "选择所属主题"}
        >
          <div className="pickerHeading">
            <strong>{group ? "选择分组" : "选择主题"}</strong>
            <button aria-label="关闭选择" onClick={() => show(false)}>
              <X />
            </button>
          </div>
          <label className="pickerSearch">
            <Search />
            <input
              autoFocus
              type="search"
              aria-label={group ? "查找或新建分组" : "查找主题"}
              placeholder={group ? "查找或输入新分组名" : "查找已有主题"}
              value={query}
              onChange={(e) => search(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape") {
                  e.stopPropagation();
                  show(false);
                }
                if (
                  e.key === "Enter" &&
                  !e.nativeEvent.isComposing &&
                  group &&
                  term
                )
                  choose(term);
              }}
            />
          </label>
          <div className="pickerOptions">
            {!matches.length && (
              <small>
                {term
                  ? "没有匹配项"
                  : group
                    ? "暂无其他分组"
                    : "暂无可添加的主题"}
              </small>
            )}
            {matches.map((id) => (
              <button key={id} title={id} onClick={() => choose(id)}>
                {title(id)}
              </button>
            ))}
          </div>
          {group ? (
            term &&
            !options.includes(term) && (
              <button onClick={() => choose(term)}>
                <Plus />
                新建「{term}」
              </button>
            )
          ) : (
            <button
              onClick={() => {
                show(false);
                createTopic();
              }}
            >
              <Plus />
              新建主题
            </button>
          )}
        </div>
      )}
      {remove !== undefined && (
        <Modal cancel={() => ask(undefined)}>
          <h2>从「{title(remove)}」移出？</h2>
          <p>
            {group
              ? "此主题将回到未分组，所属记忆不变。"
              : "只解除这篇记忆与该主题的关联。原文和其他所属主题保留。"}
          </p>
          <footer className="panelSubmit">
            <button className="panelButton" onClick={() => ask(undefined)}>
              取消
            </button>
            <button
              className="primary"
              onClick={() => {
                change(
                  group
                    ? { group: "" }
                    : { topic_ids: ids.filter((id) => id !== remove) },
                );
                ask(undefined);
              }}
            >
              确认移出
            </button>
          </footer>
        </Modal>
      )}
    </>
  );
}
export function Properties({
  doc: d,
  edit,
  createTopic,
  disabled,
  archive,
  view,
  open,
  change,
}: {
  doc: Doc;
  edit: boolean;
  createTopic: () => void;
  disabled: boolean;
  archive: () => void;
  view: View;
  open: (id: string) => void;
  change: (patch: Partial<Doc>) => void;
}) {
  const [level, setLevel] = useState<number>();

  return (
    <>
      <h2>记忆属性</h2>
      <small>{edit ? "随正文一起保存" : "修改属性后立即保存"}</small>
      <section>
        <h3>唤醒时常驻</h3>
        <div className="segments">
          {(Object.keys(pins) as Doc["pinned"][]).map((p) => (
            <button
              key={p}
              aria-label={pins[p]}
              disabled={disabled}
              aria-pressed={p === d.pinned}
              onClick={() => change({ pinned: p })}
            >
              <Pin pin={p} />
              {pins[p]}
            </button>
          ))}
        </div>
        <small>
          {
            {
              false: "按需检索",
              pinned: "唤醒时带入概要",
              core: "唤醒时带入全文",
            }[d.pinned]
          }
        </small>
      </section>
      <section>
        <h3>生命周期</h3>
        <div className="states">
          {(Object.keys(states) as Doc["status"][]).map((s) => (
            <button
              key={s}
              aria-label={states[s]}
              disabled={disabled}
              aria-pressed={s === d.status}
              onClick={() =>
                s === "archived" && d.layer === "L_topic" && d.status !== s
                  ? archive()
                  : change({ status: s })
              }
            >
              <Dot status={s} />
              {states[s]}
            </button>
          ))}
        </div>
        {d.status === "archived" && d.pinned !== "false" && (
          <p className="warning">已归档，唤醒时仍会常驻。</p>
        )}
        <h3>
          重要程度{" "}
          <b data-level={level ?? d.importance} className="levelValue">
            {level ?? d.importance} / 5
          </b>
        </h3>
        <input
          className="importanceRange"
          data-level={level ?? d.importance}
          type="range"
          aria-label="重要程度"
          min="1"
          max="5"
          disabled={disabled}
          value={level ?? d.importance}
          onChange={(e) => setLevel(+e.target.value)}
          onPointerDown={(e) => e.currentTarget.setPointerCapture(e.pointerId)}
          onPointerCancel={() => setLevel(undefined)}
          onPointerUp={(e) => {
            setLevel(undefined);
            change({ importance: +e.currentTarget.value });
          }}
          onKeyUp={(e) => {
            if (level !== undefined) {
              setLevel(undefined);
              change({ importance: +e.currentTarget.value });
            }
          }}
          onBlur={() => {
            if (level !== undefined) {
              setLevel(undefined);
              change({ importance: level });
            }
          }}
        />
      </section>
      <section>
        <Affiliations
          doc={d}
          {...{ disabled, view, open, change, createTopic }}
        />
      </section>
      {d.note_refs.length > 0 && (
        <section>
          <h3>外部笔记</h3>
          {d.note_refs.map((r) => (
            <p key={r.path}>
              {r.url ? (
                <a href={r.url}>{r.path} ↗</a>
              ) : (
                r.path + "（未找到或未配置）"
              )}
            </p>
          ))}
        </section>
      )}
      <Disclosure className="meta" label="文件信息">
        <small>编号　{d.id}</small>
        <small>更新　{d.updated || "未标注"}</small>
        <small title={d.content_hash}>
          版本　{d.content_hash.slice(0, 12)}
        </small>
      </Disclosure>
      {d.warnings.map((w) => (
        <small key={w} className="warning">
          {w}
        </small>
      ))}
    </>
  );
}
