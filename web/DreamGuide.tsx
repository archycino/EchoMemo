import { useEffect, useState } from "react";
import { BookOpen, Eye, GitCompare, Pencil, RotateCcw } from "lucide-react";
import { api, binding, type Role } from "./data";
import { Body } from "./Reader";
import { Disclosure, Modal, PageHeading, PanelState } from "./PanelUI";
import "./dreamGuide.css";

type Guide = {
  version: string;
  text: string;
  source: "default" | "custom";
  revision: number;
};
type State = {
  skill: Guide;
  default: string;
  history: { version: string; text: string; saved_at: string }[];
};

export default function DreamGuide({
  role,
  lock,
  mark,
}: {
  role: Role;
  lock: (v: boolean) => void;
  mark: (dirty: boolean) => void;
}) {
  const [data, setData] = useState<State>();
  const [draft, setDraft] = useState<string | null>(null);
  const [mode, setMode] = useState<"编辑" | "预览" | "对照">("预览");
  const [ref, setRef] = useState("default");
  const [saving, setSaving] = useState(false);
  const [notice, tell] = useState("");
  const [error, fail] = useState("");
  const [reload, refresh] = useState(0);
  const [confirm, ask] = useState<"reset" | "replace" | "default">();
  const original = data?.skill.source === "custom" ? data.skill.text : null;
  const changed = !!data && draft !== original;
  useEffect(() => {
    mark(changed);
    return () => mark(false);
  }, [changed, mark]);
  function load(d: State) {
    setData(d);
    setDraft(d.skill.source === "custom" ? d.skill.text : null);
    setRef("default");
    setMode("预览");
  }
  useEffect(() => {
    const abort = new AbortController();
    api<State>("dream-guide", binding(role), abort.signal)
      .then((d) => {
        if (!abort.signal.aborted) load(d);
      })
      .catch((e) => {
        if (!abort.signal.aborted) fail(e.message);
      });
    return () => abort.abort();
  }, [role.library, reload]);
  function reset() {
    ask(undefined);
    setData(undefined);
    tell("");
    fail("");
    refresh((n) => n + 1);
  }
  async function save() {
    if (!data || saving) return;
    setSaving(true);
    lock(true);
    fail("");
    tell("");
    try {
      load(
        await api<State>("dream-guide/save", {
          ...binding(role),
          revision: data.skill.revision,
          expected_version: data.skill.version,
          text: draft,
        }),
      );
      tell("已保存。连接此角色的助手下次开始整理时会取得新版。");
    } catch (e) {
      fail((e as Error).message);
    } finally {
      setSaving(false);
      lock(false);
    }
  }
  if (!data)
    return (
      <div className="panelLoading">
        <PanelState
          title={error ? "无法读取整理指南" : "正在读取整理指南…"}
          error={!!error}
          loading={!error}
        >
          {error && (
            <>
              {error}
              <button className="panelButton" onClick={reset}>
                重新载入
              </button>
            </>
          )}
        </PanelState>
      </div>
    );
  const text = draft ?? data.default;
  const reference =
    ref === "default"
      ? data.default
      : ref === "current"
        ? data.skill.text
        : data.history.find((h) => h.version === ref)!.text;
  function edit(value: string | null) {
    setDraft(value);
    tell("");
  }
  function useReference(useDefault = false) {
    ask(undefined);
    edit(useDefault || ref === "default" ? null : reference);
    setMode("预览");
  }
  return (
    <section className="dreamGuide" aria-label="整理指南">
      <PageHeading
        title="整理指南"
        description="连接当前角色的助手开始整理时，会读取这里生效的整理指南。"
        icon={BookOpen}
      />
      <div className="guideBar">
        <div className="segments" role="group" aria-label="指南视图">
          {(
            [
              ["预览", Eye],
              ["编辑", Pencil],
              ["对照", GitCompare],
            ] as const
          ).map(([x, Icon]) => (
            <button
              key={x}
              aria-pressed={mode === x}
              onClick={() => setMode(x)}
            >
              <Icon />
              {x}
            </button>
          ))}
        </div>
        <span className="panelPill" data-tone={changed ? "warning" : "active"}>
          {changed
            ? draft === null
              ? "待恢复默认 · 未保存"
              : "草稿 · 未保存"
            : data.skill.source === "default"
              ? "内置默认 · 随版本更新"
              : "自定义 · 升级时保留"}{" "}
          · {text.length.toLocaleString()} 字符
        </span>
        <div>
          {mode !== "对照" && draft !== null && (
            <button
              className="panelButton"
              disabled={saving}
              onClick={() => (changed ? ask("default") : useReference(true))}
            >
              恢复默认
            </button>
          )}
          <button
            className="panelButton"
            onClick={() => (changed ? ask("reset") : reset())}
            disabled={saving}
          >
            <RotateCcw />
            {changed ? "放弃草稿" : "重新载入"}
          </button>
          <button
            className="primary"
            disabled={saving || !changed || !text.trim() || text.length > 64000}
            onClick={save}
          >
            {saving ? "保存中…" : "保存指南"}
          </button>
        </div>
      </div>
      {notice && (
        <p className="panelNotice" role="status">
          {notice}
        </p>
      )}
      {error && (
        <PanelState title="保存未完成" error>
          {error}
          <button
            className="panelButton"
            onClick={() => (changed ? ask("reset") : reset())}
          >
            重新载入
          </button>
        </PanelState>
      )}
      {mode === "对照" ? (
        <>
          <div className="guideBar guideCompareBar">
            <label>
              对照版本{" "}
              <select value={ref} onChange={(e) => setRef(e.target.value)}>
                <option value="default">内置默认</option>
                <option value="current">当前生效</option>
                {data.history.map((h) => (
                  <option key={h.version} value={h.version}>
                    {new Date(
                      h.saved_at.replace(" ", "T").replace(/(?<!Z)$/, "Z"),
                    ).toLocaleString("zh-CN")}
                  </option>
                ))}
              </select>
            </label>
            <button
              className="panelButton"
              disabled={saving || ref === "current"}
              onClick={() => (changed ? ask("replace") : useReference())}
            >
              {ref === "default" ? "恢复默认" : "使用所选版本"}
            </button>
            <span>
              {reference === text ? "两份正文相同" : "两份正文有差异"} ·
              保存后生效
            </span>
          </div>
          <div className="guidePair">
            <section>
              <h3>对照版本</h3>
              <div className="guideCompareText">
                <Body text={reference} />
              </div>
              <Disclosure label="Markdown 原文">
                <pre className="panelCode">{reference}</pre>
              </Disclosure>
            </section>
            <section>
              <h3>{changed ? "待保存" : "当前生效"}</h3>
              <div className="guideCompareText">
                <Body text={text} />
              </div>
              <Disclosure label="Markdown 原文">
                <pre className="panelCode">{text}</pre>
              </Disclosure>
            </section>
          </div>
        </>
      ) : mode === "编辑" ? (
        <section className="guideEditor">
          <h3>
            <Pencil /> 指南源码 <small>Markdown</small>
          </h3>
          <textarea
            aria-label="编辑整理指南"
            value={text}
            disabled={saving}
            spellCheck={false}
            onChange={(e) =>
              edit(
                e.target.value === data.default && original === null
                  ? null
                  : e.target.value,
              )
            }
          />
        </section>
      ) : (
        <section className="guideDocument">
          <Body text={text} />
          <Disclosure label="查看助手收到的 Markdown 原文">
            <pre className="panelCode" aria-label="指南原文">
              {text}
            </pre>
          </Disclosure>
        </section>
      )}
      <footer>
        <span title={data.skill.version}>在「对照」中查看历史指南。</span>
        {text.length > 64000
          ? " 超过 64000 字符。"
          : !text.trim()
            ? " 指南不能为空。"
            : ""}
      </footer>
      {confirm && (
        <Modal cancel={() => ask(undefined)}>
          <h2>
            {confirm === "reset" ? "放弃指南草稿？" : "用所选版本替换草稿？"}
          </h2>
          <p>
            {confirm === "reset"
              ? "将重新载入当前生效的指南。"
              : "所选版本会放入草稿，保存后才会生效。"}
          </p>
          <footer className="panelSubmit">
            <button className="panelButton" onClick={() => ask(undefined)}>
              取消
            </button>
            <button
              className="panelDanger"
              onClick={
                confirm === "reset"
                  ? reset
                  : () => useReference(confirm === "default")
              }
            >
              {confirm === "reset" ? "放弃并载入" : "替换草稿"}
            </button>
          </footer>
        </Modal>
      )}
    </section>
  );
}
