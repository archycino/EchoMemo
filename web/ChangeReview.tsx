import { useEffect, useRef, useState } from "react";
import { api, binding, pins, type Role } from "./data";
import { ChevronRight, ClipboardList, Check, Undo2 } from "lucide-react";
import { Disclosure, Modal, PanelState, ShareImpact } from "./PanelUI";
import { ReadButton } from "./Kind";

type Change = {
  tx: string;
  time: string;
  state: string;
  reviewed: boolean;
  undone: boolean;
  files: string[];
  info: {
    actor?: string;
    documents?: [string, string][];
    round_id?: string;
    item_id?: string;
    reason?: string;
    evidence?: string[];
    operation?: string;
    undo?: string[];
  };
};
type FileView = {
  path: string;
  old: string | null;
  new: string | null;
  current: string | null;
  diff: string;
  applied: boolean;
};
type Detail = Omit<Change, "files"> & { files: FileView[] };
type Plan = {
  token: string;
  accepted: string[];
  blocked: { ids: string[]; reason: string }[];
  versions: string[];
  effects: { recipient: string; effect: string; id: string; title: string }[];
  files: {
    path: string;
    id: string;
    current: string | null;
    target: string | null;
    diff: string;
    pinned: string | null;
    topics: string[];
  }[];
};
const time = (r: Change | Detail) =>
  new Date(r.time).toLocaleString("zh-CN", { hour12: false });
const group = (r: Change) =>
  r.info.round_id && r.info.item_id
    ? JSON.stringify([r.info.round_id, r.info.item_id])
    : r.tx;
const documents = (r: Change) =>
  r.info.documents?.map(([id, name]) => name + "（" + id + "）").join("、");
const source = (r: Change) =>
  r.info.actor === "memory_write"
    ? "记忆写入"
    : r.info.actor === "memory_manage"
      ? "记忆管理"
      : r.info.actor || "本库写入";
const title = (r: Change) =>
  r.info.undo
    ? "撤回 · " +
      (r.info.documents?.map(([, name]) => name).join("、") || "记忆修改")
    : r.info.reason ||
      r.info.documents?.map(([, name]) => name).join("、") ||
      "记忆修改";
const status = (r: Change | Detail) =>
  r.state !== "committed" ? "未完整提交" : r.undone ? "已撤回" : "已写入";
function Compare({
  diff,
  a,
  b,
}: {
  diff: string;
  a: string | null;
  b: string | null;
}) {
  return (
    <>
      {/(?:^|\n)[+ -]glossary_terms\s*:/m.test(diff) && (
        <p className="reviewKeywordHint">
          唤醒关键词 · 原文字段 <code>glossary_terms</code>
        </p>
      )}
      {diff ? (
        <pre className="patch">
          {diff
            .split("\n")
            .slice(2)
            .map((line, i) => (
              <span
                key={i}
                className={
                  line.startsWith("+")
                    ? "added"
                    : line.startsWith("-")
                      ? "removed"
                      : line.startsWith("@")
                        ? "hunk"
                        : ""
                }
              >
                {line || " "}
              </span>
            ))}
        </pre>
      ) : (
        <p>没有逐行文字差异，请核对原文和文件状态。</p>
      )}
      <Disclosure label="对照全文">
        <div className="reviewCompare">
          <section>
            <h4>改前</h4>
            <pre className="panelCode">{a ?? "文件不存在"}</pre>
          </section>
          <section>
            <h4>改后</h4>
            <pre className="panelCode">{b ?? "移入回收站"}</pre>
          </section>
        </div>
      </Disclosure>
    </>
  );
}
export default function ChangeReview({
  role,
  revision,
  query,
  refresh,
  changed,
  read,
  titles,
}: {
  role: Role;
  revision: number;
  query: string;
  refresh: () => void;
  changed: () => void;
  read: (id: string) => void;
  titles: Map<string, string>;
}) {
  const [rows, set] = useState<Change[]>(),
    [detail, show] = useState<Detail[]>(),
    [plan, preview] = useState<Plan>(),
    [whole, round] = useState(false),
    [error, fail] = useState(""),
    [note, say] = useState(""),
    [busy, lock] = useState(false),
    [only, filter] = useState(false);
  const request = useRef("");
  const call = <T,>(
    action: string,
    fields: object = {},
    signal?: AbortSignal,
  ) => api<T>("changes", { ...binding(role), action, ...fields }, signal);
  useEffect(() => {
    const c = new AbortController();
    set(undefined);
    show(undefined);
    fail("");
    call<Change[]>("list", {}, c.signal)
      .then((v) => {
        if (!c.signal.aborted) set(v);
      })
      .catch((e) => {
        if (!c.signal.aborted) fail(e.message);
      });
    return () => c.abort();
  }, [revision, role.fingerprint]);
  async function work(fn: () => Promise<void>) {
    lock(true);
    fail("");
    say("");
    try {
      await fn();
    } catch (e) {
      fail(String(e));
    } finally {
      lock(false);
    }
  }
  const tx = detail?.[0]?.tx,
    seen = detail?.every((r) => r.reviewed);
  const groups = new Map<string, Change[]>();
  for (const r of rows || []) {
    const k = group(r);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k)!.push(r);
  }
  const timeline = new Map<string, Change[][]>();
  for (const item of groups.values()) {
    if (only && item.every((r) => r.reviewed)) continue;
    if (
      !item.some((r) =>
        [
          title(r),
          documents(r),
          ...r.files,
          r.info.round_id,
          r.info.item_id,
          r.tx,
          ...(r.info.evidence || []),
        ]
          .join(" ")
          .toLowerCase()
          .includes(query.toLowerCase()),
      )
    )
      continue;
    const k = item[0].info.round_id
      ? "round:" + item[0].info.round_id
      : item[0].tx;
    if (!timeline.has(k)) timeline.set(k, []);
    timeline.get(k)!.push(item);
  }
  const names = (ids: string[]) =>
    [
      ...new Set(
        ids
          .map((id) => rows?.find((r) => r.tx === id))
          .filter((r): r is Change => !!r)
          .map(title),
      ),
    ].join("、");
  function begin(all: boolean) {
    work(async () => {
      round(all);
      preview(await call<Plan>("undo", { tx, whole: all }));
      request.current = crypto.randomUUID();
    });
  }
  return (
    <div className="changeReview">
      <div className="reviewFilter">
        <h3 className="reviewSectionTitle">
          <ClipboardList /> 写入与整理记录
        </h3>
        <label>
          <input
            type="checkbox"
            checked={only}
            onChange={(e) => filter(e.target.checked)}
          />{" "}
          只看未审阅的写入
        </label>
      </div>
      {error && !plan && (
        <PanelState title="未能完成此操作" error>
          {error}
        </PanelState>
      )}
      {note && (
        <p className="panelNotice" role="status">
          {note}
        </p>
      )}
      {!rows && !error && <PanelState title="正在读取写入记录…" loading />}
      {rows && !timeline.size && (
        <PanelState
          title={query || only ? "没有匹配的写入记录" : "暂无写入记录"}
          icon={ClipboardList}
        >
          {query || only
            ? "可以修改搜索词或取消未审阅筛选。"
            : "在开始保留修改历史之前的操作不会显示。"}
        </PanelState>
      )}
      {[...timeline].map(([key, items]) => (
        <section key={key}>
          {items[0][0].info.round_id && (
            <h3>整理 · {items[0][0].info.round_id}</h3>
          )}
          {items.map((item) => {
            const r = item[0],
              open = tx === r.tx,
              reviewed = item.every((x) => x.reviewed);
            return (
              <div className="reviewItem" key={r.tx}>
                <button
                  disabled={busy}
                  aria-expanded={open}
                  onClick={() =>
                    work(async () =>
                      show(
                        open
                          ? undefined
                          : await call<Detail[]>("detail", { tx: r.tx }),
                      ),
                    )
                  }
                >
                  <ChevronRight aria-hidden="true" />
                  <span>
                    {title(r)}
                    <small>
                      {time(r)} · {source(r)}
                      {r.info.item_id ? " · " + r.info.item_id : ""} ·{" "}
                      {item.length} 次写入
                    </small>
                  </span>
                  <div className="reviewBadges">
                    <span className="panelPill">
                      {[...new Set(item.map(status))].join("、")}
                    </span>
                    <span
                      className="panelPill"
                      data-tone={reviewed ? undefined : "unreviewed"}
                    >
                      {reviewed ? "已审阅" : "未审阅"}
                    </span>
                  </div>
                </button>
                {open && detail && (
                  <div className="reviewBody">
                    {[...detail].reverse().map((d) => (
                      <section key={d.tx}>
                        <small title={d.tx}>
                          {time(d)} · {status(d)}
                        </small>
                        {d.info.reason && <p>{d.info.reason}</p>}
                        {d.info.evidence?.length ? (
                          <div className="reviewEvidence">
                            <b>整理依据</b>
                            <ul>
                              {d.info.evidence.map((id, i) => (
                                <li key={id + i}>
                                  {titles.get(id) || id}
                                  {titles.has(id) && (
                                    <ReadButton
                                      title={titles.get(id)!}
                                      onClick={() => read(id)}
                                    />
                                  )}
                                </li>
                              ))}
                            </ul>
                          </div>
                        ) : null}
                        {d.info.undo && (
                          <p>
                            撤回了　{names(d.info.undo)} ·{" "}
                            {d.info.undo.join("、")}
                          </p>
                        )}
                        {d.files.map((f) => (
                          <div key={f.path}>
                            <h4>
                              {f.path}{" "}
                              {!f.applied && " · 未确认写入，以下为计划差异"}
                            </h4>
                            <Compare diff={f.diff} a={f.old} b={f.new} />
                            {f.current !== f.new && (
                              <Disclosure label="当前与当时不同，查看现文">
                                <pre className="panelCode">
                                  {f.current ?? "当前位置没有文件"}
                                </pre>
                              </Disclosure>
                            )}
                          </div>
                        ))}
                      </section>
                    ))}
                    <div className="toolLine">
                      <button
                        className="panelButton"
                        disabled={busy}
                        onClick={() =>
                          work(async () => {
                            await call("mark", {
                              tx,
                              versions: detail.map((x) => x.tx),
                              reviewed: !seen,
                            });
                            const versions = new Set(detail.map((x) => x.tx));
                            set((prev) =>
                              prev?.map((x) =>
                                versions.has(x.tx)
                                  ? { ...x, reviewed: !seen }
                                  : x,
                              ),
                            );
                            show(
                              detail.map((x) => ({ ...x, reviewed: !seen })),
                            );
                          })
                        }
                      >
                        <Check /> {seen ? "取消已审阅" : "标为已审阅"}
                      </button>
                      <button
                        className="panelButton"
                        disabled={busy}
                        onClick={() => begin(false)}
                      >
                        <Undo2 /> 预览撤回此项
                      </button>
                      {r.info.round_id && (
                        <button
                          className="panelButton"
                          disabled={busy}
                          onClick={() => begin(true)}
                        >
                          预览整轮撤回
                        </button>
                      )}
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </section>
      ))}
      {plan && (
        <Modal
          className="trashDialog undoDialog"
          label="撤回预览"
          cancel={() => {
            if (!busy) preview(undefined);
          }}
        >
          <>
            <h2>{whole ? "撤回整轮整理" : "撤回此项"}</h2>
            {whole && <p>包括筛选之外的事项。已撤回的写入会跳过。</p>}
            <div className="undoSummary">
              <div>
                <span className="panelPill" data-tone="active">
                  将撤回
                </span>
                <p>{names(plan.accepted) || "没有可以直接撤回的修改。"}</p>
              </div>
              {plan.blocked.length > 0 && (
                <div className="undoBlocked">
                  <span className="panelPill" data-tone="warning">
                    保留现文
                  </span>
                  {plan.blocked.map((b) => (
                    <div key={b.ids[0]}>
                      <b>{names(b.ids)}</b>
                      <p>{b.reason}</p>
                    </div>
                  ))}
                </div>
              )}
            </div>
            {plan.files.length > 0 && (
              <h3 className="reviewSectionTitle">
                原文变化 · {plan.files.length} 篇
              </h3>
            )}
            {plan.files.map((f) => (
              <section className="undoFile" key={f.path}>
                <h3>{f.path}</h3>
                <p>
                  {f.target === null
                    ? "移入回收站"
                    : (f.current === null ? "从回收站恢复" : "恢复内容") +
                      " · " +
                      (f.pinned === "false"
                        ? "不常驻"
                        : "常驻" + pins[f.pinned as keyof typeof pins]) +
                      " · 主题 " +
                      (f.topics.join("、") || "无")}
                </p>
                <Compare diff={f.diff} a={f.current} b={f.target} />
              </section>
            ))}
            {plan.effects.length ? (
              <ShareImpact effects={plan.effects} />
            ) : plan.files.length > 0 ? (
              <p>没有涉及的共享受众。</p>
            ) : null}
            {error && (
              <PanelState title="撤回未完成" error>
                {error}
              </PanelState>
            )}
            <footer className="panelSubmit">
              <button
                className="panelButton"
                disabled={busy}
                onClick={() => preview(undefined)}
              >
                关闭
              </button>
              {!!plan.files.length && (
                <button
                  className="primary"
                  disabled={busy}
                  onClick={() =>
                    work(async () => {
                      await call("undo", {
                        tx,
                        whole,
                        token: plan.token,
                        request_id: request.current,
                      });
                      preview(undefined);
                      say(
                        "已写回 " +
                          plan.files.length +
                          " 篇。" +
                          (plan.blocked.length
                            ? "其余列明的内容保持原状。"
                            : ""),
                      );
                      refresh();
                      changed();
                    })
                  }
                >
                  确认撤回并更新 {plan.files.length} 篇
                </button>
              )}
            </footer>
          </>
        </Modal>
      )}
    </div>
  );
}
