import { useEffect, useRef, useState } from "react";
import { ChevronRight, RotateCcw, Trash2 } from "lucide-react";
import { api, binding, Failure, pins, type Role } from "./data";
import { Body } from "./Reader";
import {
  Disclosure,
  Modal,
  PageHeading,
  PanelState,
  SearchInput,
  ShareImpact,
} from "./PanelUI";
import "./trash.css";

type Item = {
  id: string;
  title: string;
  content_hash: string;
  entry_id?: string;
};
type Plan = Item & {
  token: string;
  rel_path: string;
  pinned: keyof typeof pins;
  topics: string[];
  relations: string[][];
  successor?: string;
  effects: { recipient: string; effect: string; title: string; id: string }[];
};
type Entry = Plan & {
  entry_id: string;
  reason: string;
  actor: string;
  time: string;
  round_id?: string;
  item_id?: string;
  markdown: string;
  body: string;
};
type Page = { entries: Entry[]; next_offset: number | null };
const message = (e: unknown) => (e instanceof Error ? e.message : String(e));
const trashTime = new Intl.DateTimeFormat("zh-CN", {
  dateStyle: "short",
  timeStyle: "short",
  hour12: false,
});
export function TrashDialog({
  role,
  item,
  done,
  cancel,
}: {
  role: Role;
  item: Item;
  done: (id: string) => void;
  cancel: () => void;
}) {
  const [plan, setPlan] = useState<Plan>(),
    [error, fail] = useState(""),
    [busy, lock] = useState(true),
    [reason, setReason] = useState(""),
    [request, setRequest] = useState<{
      request_id: string;
      token: string;
      reason: string;
    }>(),
    [revision, retry] = useState(0);
  const submitting = useRef(false);
  const { entry_id, content_hash, id } = item;
  const restore = !!item.entry_id;
  const label = restore ? "恢复这一篇" : "移入回收站";

  useEffect(() => {
    const abort = new AbortController();
    lock(true);
    fail("");
    setPlan(undefined);
    api<Plan>(
      "trash",
      {
        ...binding(role),
        action: restore ? "trash_restore" : "trash",
        node_id: restore ? undefined : id,
        entry_id,
        expected_hash: content_hash,
      },
      abort.signal,
    )
      .then((result) => {
        if (!abort.signal.aborted) setPlan(result);
      })
      .catch((e) => {
        if (!abort.signal.aborted) fail(message(e));
      })
      .finally(() => {
        if (!abort.signal.aborted) lock(false);
      });
    return () => abort.abort();
  }, [role, restore, id, entry_id, content_hash, revision]);

  async function submit() {
    if (!plan || busy || submitting.current) return;
    const attempt = request ?? {
      request_id: crypto.randomUUID(),
      token: plan.token,
      reason,
    };
    setRequest(attempt);
    submitting.current = true;
    lock(true);
    fail("");
    try {
      const result = await api<{ id: string; ok: boolean }>("trash", {
        ...binding(role),
        action: restore ? "trash_restore" : "trash",
        node_id: restore ? undefined : id,
        entry_id,
        expected_hash: content_hash,
        ...attempt,
      });
      if (!result.ok || result.id !== id)
        throw new Failure("invalid_response", "工作台没有返回有效的回执。");
      done(result.id);
    } catch (e) {
      fail(message(e));
      if (!(e instanceof Failure && e.resultUnknown)) {
        setRequest(undefined);
        setPlan(undefined);
      }
    } finally {
      submitting.current = false;
      lock(false);
    }
  }
  return (
    <Modal
      className="trashDialog"
      label={label}
      cancel={() => {
        if (!busy) cancel();
      }}
    >
      <small>
        {role.name} · {item.id}
      </small>
      <h2>
        {label} · {item.title}
      </h2>
      {busy && !plan && !error && <PanelState title="正在核对影响…" loading />}
      {plan && (
        <>
          <p>
            {restore
              ? "按原编号和原位置恢复。其他篇目的后续修改会保留。"
              : "这篇将退出唤醒、查找和共享，可从「整理 → 回收站」恢复。仍需查阅的历史可以归档。"}
          </p>
          <dl className="panelFacts">
            <dt>原位置</dt>
            <dd>{plan.rel_path}</dd>
            <dt>常驻</dt>
            <dd>{pins[plan.pinned]}</dd>
            <dt>所属主题</dt>
            <dd>{plan.topics.join("、") || "无"}</dd>
          </dl>
          {plan.relations.length > 0 && (
            <p>
              {restore ? "移入时记录了" : "涉及"} {plan.relations.length}{" "}
              条关系。其他原文不会随之修改。
            </p>
          )}
          <ShareImpact effects={plan.effects} />
          {!restore && (
            <label>
              原因（可选）
              <input
                value={reason}
                disabled={busy || !!request}
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
          )}
        </>
      )}
      {error && (
        <PanelState title={request ? "操作结果待确认" : "操作未完成"} error>
          {error}
          {request && "可以用同一收据重试并核对结果。"}
        </PanelState>
      )}
      <footer className="panelSubmit">
        <button className="panelButton" disabled={busy} onClick={cancel}>
          {request ? "关闭" : "取消"}
        </button>
        {error && !request && (
          <button
            className="panelButton"
            disabled={busy}
            onClick={() => retry((n) => n + 1)}
          >
            重新核对
          </button>
        )}
        {plan && (
          <button
            className={restore ? "primary" : "panelDanger"}
            disabled={busy}
            onClick={submit}
          >
            {request
              ? "重试并核对结果"
              : plan.effects.some((e) => e.effect === "新增可读")
                ? "确认共享并" + label
                : "确认" + label}
          </button>
        )}
      </footer>
    </Modal>
  );
}

export default function TrashPage({
  role,
  read,
  restored,
}: {
  role: Role;
  read: (id: string) => void;
  restored: (id: string) => void;
}) {
  const [query, search] = useState(""),
    [offset, page] = useState(0),
    [data, list] = useState<Page>(),
    [selected, select] = useState(""),
    [entry, show] = useState<Entry>(),
    [error, fail] = useState(""),
    [readError, failRead] = useState(""),
    [readRevision, retryRead] = useState(0),
    [revision, retry] = useState(0);
  const [restoring, setRestoring] = useState<Entry>();
  useEffect(() => {
    const c = new AbortController();
    fail("");
    list(undefined);
    api<Page>(
      "trash",
      { ...binding(role), action: "trash_list", query, offset },
      c.signal,
    )
      .then((r) => {
        if (!c.signal.aborted) {
          list(r);
          select((id) =>
            r.entries.some((e) => e.entry_id === id)
              ? id
              : r.entries[0]?.entry_id || "",
          );
        }
      })
      .catch((e) => {
        if (!c.signal.aborted) fail(message(e));
      });
    return () => c.abort();
  }, [role, query, offset, revision]);
  useEffect(() => {
    show(undefined);
    failRead("");
    if (!selected || !data) return;
    const c = new AbortController();
    api<Entry>(
      "trash",
      { ...binding(role), action: "trash_read", entry_id: selected },
      c.signal,
    )
      .then((r) => {
        if (!c.signal.aborted) show(r);
      })
      .catch((e) => {
        if (!c.signal.aborted) failRead(message(e));
      });
    return () => c.abort();
  }, [role, selected, data, readRevision]);
  return (
    <div className="trashWorkspace">
      <PageHeading
        title="回收站"
        icon={Trash2}
        description="查看移入回收站的原件，按原编号和位置恢复。"
      />
      <div className="trashPage">
        <section>
          <SearchInput
            className="trashSearch"
            label="按原名或编号查找"
            placeholder="按原名或编号查找"
            value={query}
            onValueChange={(value) => {
              search(value);
              page(0);
            }}
          />
          {!data && !error && <PanelState title="正在读取回收站…" loading />}
          {data?.entries.map((r) => (
            <button
              className="trashRow"
              key={r.entry_id}
              aria-pressed={selected === r.entry_id}
              onClick={() => {
                fail("");
                select(r.entry_id);
              }}
            >
              <span>
                <b>{r.title}</b>
                <small>
                  {r.id} ·{" "}
                  <time dateTime={r.time}>
                    {trashTime.format(new Date(r.time))}
                  </time>
                </small>
              </span>
              <ChevronRight aria-hidden="true" />
            </button>
          ))}
          {data && !data.entries.length && (
            <PanelState
              title={query ? "没有匹配项" : "回收站为空"}
              icon={Trash2}
            >
              {query ? "可换一个名称或编号查找。" : "移入的原件会在这里保留。"}
            </PanelState>
          )}
          {(offset > 0 || data?.next_offset != null) && (
            <div className="panelPagination" aria-label="回收站翻页">
              <button
                className="panelButton"
                disabled={!offset || !data}
                onClick={() => page(offset - 40)}
              >
                上一页
              </button>
              <small>第 {offset / 40 + 1} 页</small>
              <button
                className="panelButton"
                disabled={data?.next_offset == null}
                onClick={() => page(data!.next_offset!)}
              >
                下一页
              </button>
            </div>
          )}
          {error && (
            <PanelState title="无法读取回收站" error>
              {error}{" "}
              <button
                className="panelButton"
                onClick={() => retry((n) => n + 1)}
              >
                重试
              </button>
            </PanelState>
          )}
        </section>
        {data && selected && (!entry || entry.entry_id !== selected) && (
          <section className="trashDetail">
            <PanelState
              title={readError ? "无法读取原件" : "正在读取原件…"}
              error={!!readError}
              loading={!readError}
            >
              {readError && (
                <>
                  {readError}
                  <button
                    className="panelButton"
                    onClick={() => retryRead((n) => n + 1)}
                  >
                    重试
                  </button>
                </>
              )}
            </PanelState>
          </section>
        )}
        {entry && entry.entry_id === selected && data && (
          <section className="trashDetail">
            <div className="trashDetailHeading">
              <div>
                <span className="panelPill" data-tone="active">
                  只读原件
                </span>
                <h2>{entry.title}</h2>
                <small>
                  {entry.id} · {entry.actor} ·{" "}
                  <time dateTime={entry.time}>
                    {trashTime.format(new Date(entry.time))}
                  </time>
                </small>
              </div>
              <button className="primary" onClick={() => setRestoring(entry)}>
                <RotateCcw /> 恢复这一篇
              </button>
            </div>
            {entry.reason && (
              <p className="trashReason">
                <b>移入原因</b> {entry.reason}
              </p>
            )}
            {entry.successor && (
              <p>
                承接篇{" "}
                <button onClick={() => read(entry.successor!)}>
                  {entry.successor}
                </button>
                　恢复这一篇会保留合并时的其他修改。
              </p>
            )}
            <div className="trashDocument">
              <Body text={entry.body} title={entry.title} />
            </div>
            <Disclosure label="原位置、归属与关系">
              <dl className="panelFacts">
                <dt>原位置</dt>
                <dd>{entry.rel_path}</dd>
                <dt>常驻</dt>
                <dd>{pins[entry.pinned]}</dd>
                <dt>所属主题</dt>
                <dd>{entry.topics.join("、") || "无"}</dd>
                {entry.round_id && (
                  <>
                    <dt>整理轮次</dt>
                    <dd>
                      {entry.round_id} {entry.item_id}
                    </dd>
                  </>
                )}
                {entry.relations.length > 0 && (
                  <>
                    <dt>原有关系</dt>
                    <dd>
                      <ul>
                        {entry.relations.map((r) => (
                          <li key={JSON.stringify(r)}>{r.join("　")}</li>
                        ))}
                      </ul>
                    </dd>
                  </>
                )}
              </dl>
            </Disclosure>
            <Disclosure label="查看完整 Markdown 原文">
              <pre className="panelCode">{entry.markdown}</pre>
            </Disclosure>
          </section>
        )}
      </div>
      {restoring && (
        <TrashDialog
          role={role}
          item={restoring}
          cancel={() => setRestoring(undefined)}
          done={(id) => {
            setRestoring(undefined);
            retry((n) => n + 1);
            restored(id);
          }}
        />
      )}
    </div>
  );
}
