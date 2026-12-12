import { useEffect, useState } from "react";
import {
  BookOpen,
  Network,
  RefreshCw,
  Search,
  ShieldCheck,
} from "lucide-react";
import { api, binding, type Role } from "./data";
import { Modal, PageHeading, PanelState, usePanelToast } from "./PanelUI";
import "./recallSettings.css";

type State = {
  enabled: boolean;
  ready: boolean;
  revision: string;
  error: string;
  url: string;
  model: string;
  prefix: string;
  has_key: boolean;
  indexed: number;
  total: number;
};
type SettingsProps = {
  role: Role;
  busy: boolean;
  lock: (v: boolean) => void;
  mark: (v: boolean) => void;
};

export function RecallSettings(props: SettingsProps) {
  return (
    <section className="readingPaths recallSettings" aria-label="召回设置">
      <PageHeading title="召回设置" icon={Search} />
      <div className="pathBox">
        <div className="pathRow">
          <div>
            <b>
              <BookOpen /> 主动回忆 · Agentic RAG
            </b>
            <p>
              助手按当前问题浏览目录、查找线索、精读原文，也可以沿关系继续查证。
            </p>
          </div>
          <span className="panelPill" data-tone="active">
            始终可用
          </span>
        </div>
        <div className="pathRow">
          <div>
            <b>
              <Search /> 关键词搜索
            </b>
            <p>
              使用本机 SQLite FTS5
              全文搜索引擎，按词查找，可包含获准阅读的共享记忆。
            </p>
          </div>
          <span className="panelPill" data-tone="active">
            始终可用
          </span>
        </div>
      </div>
      <VectorSettings {...props} />
    </section>
  );
}

function VectorSettings({ role, busy, lock, mark }: SettingsProps) {
  const [state, set] = useState<State>();
  const [url, address] = useState(""),
    [model, choose] = useState(""),
    [prefix, instruct] = useState("");
  const [key, secret] = useState(""),
    [authorized, allow] = useState(false);
  const [error, fail] = useState("");
  const [building, setBuilding] = useState(false);
  const [confirm, ask] = useState(false);
  const [revision, retry] = useState(0);
  const notify = usePanelToast();
  const changed =
    !!state &&
    (url !== state.url ||
      model !== state.model ||
      prefix !== state.prefix ||
      !!key ||
      authorized);
  useEffect(() => {
    mark(changed);
    return () => mark(false);
  }, [changed, mark]);
  function load(v: State) {
    set(v);
    address(v.url);
    choose(v.model);
    instruct(v.prefix);
    secret("");
    allow(false);
  }
  useEffect(() => {
    const controller = new AbortController();
    api<State>("recall-settings", binding(role), controller.signal)
      .then((v) => {
        if (!controller.signal.aborted) load(v);
      })
      .catch((e) => {
        if (!controller.signal.aborted) fail(e.message);
      });
    return () => controller.abort();
  }, [role.library, revision]);
  async function act(
    action: "test" | "enable" | "disable" | "rebuild" | "refresh",
  ) {
    if (!state || busy) return;
    lock(true);
    fail("");
    setBuilding(action === "enable" || action === "rebuild");
    try {
      const base = binding(role);
      if (action === "refresh") {
        const next = await api<State>("recall-settings", base);
        if (next.revision === state.revision) set(next);
        else load(next);
        notify(
          next.revision === state.revision
            ? "已刷新索引状态。"
            : "配置已在其他窗口更新，已载入最新设置。",
        );
        return;
      }
      const edit = {
        ...base,
        action,
        revision: state.revision,
        ...(action === "enable" || action === "test"
          ? { url, model, prefix, key, authorized }
          : {}),
      };
      if (action === "test") {
        const r = await api<{ dimension: number }>(
          "recall-settings/save",
          edit,
        );
        notify(
          "连接成功，返回 " +
            r.dimension +
            " 维。仅发送了测试短句，未更改配置。",
        );
        return;
      }
      const next = await api<State>("recall-settings/save", edit);
      load(next);
      ask(false);
      notify(
        !next.enabled
          ? "已关闭并清除本机密钥和向量缓存。"
          : next.error
            ? "已保存授权，请检查下方状态。"
            : next.ready
              ? "本角色已可使用向量查找。"
              : "已建立索引，近期变化尚未同步。",
      );
    } catch (e) {
      if (action === "disable") fail((e as Error).message);
      else notify((e as Error).message, "error");
    } finally {
      setBuilding(false);
      lock(false);
    }
  }
  if (!state)
    return (
      <PanelState
        title={error ? "无法读取语义搜索设置" : "正在读取语义搜索设置…"}
        error={!!error}
        loading={!error}
      >
        {error && (
          <>
            {error}
            <button
              className="panelButton"
              onClick={() => {
                fail("");
                retry(revision + 1);
              }}
            >
              重试
            </button>
          </>
        )}
      </PanelState>
    );
  const label = !state.enabled
    ? "未启用"
    : state.error
      ? "已配置 · 待检查"
      : state.ready
        ? "已启用"
        : "已配置 · 待更新";
  return (
    <>
      <div className="vectorSection">
        <div className="pathRow">
          <div>
            <b>
              <Network /> 语义搜索·向量
            </b>
            <p>只记得大意时可按意思查找。仅查本库。</p>
          </div>
          <span
            className="panelPill"
            data-tone={
              state.enabled
                ? state.ready && !state.error
                  ? "active"
                  : "warning"
                : undefined
            }
          >
            {label}
          </span>
        </div>
        {state.enabled && (
          <dl className="panelFacts vectorFacts">
            <dt>当前模型</dt>
            <dd>{state.model}</dd>
            <dt>接口</dt>
            <dd>{state.url}</dd>
            <dt>索引进度</dt>
            <dd>
              {state.indexed}/{state.total} 篇
              {state.has_key ? " · 已保存密钥" : ""}
            </dd>
          </dl>
        )}
        {state.error && (
          <PanelState title="索引需要检查" error>
            {state.error}
          </PanelState>
        )}
        {state.enabled && (
          <div className="vectorActions">
            <button
              className="panelButton"
              disabled={busy}
              onClick={() => act("refresh")}
            >
              <RefreshCw />
              刷新状态
            </button>
            <button
              className="panelButton"
              disabled={busy}
              onClick={() => act("rebuild")}
            >
              重建当前索引
            </button>
            <button
              className="panelDanger"
              disabled={busy}
              onClick={() => {
                fail("");
                ask(true);
              }}
            >
              关闭并清除密钥和缓存
            </button>
          </div>
        )}
        <details className="vectorConfig panelDisclosure">
          <summary>配置向量接口</summary>
          <div className="panelDisclosureBody">
            <p>
              使用兼容 OpenAI Embeddings
              的接口。测试连接只发送固定示例短句。重新保存时请重新填写所需密钥。
            </p>
            <fieldset
              disabled={busy}
              onChange={() => {
                allow(false);
              }}
            >
              <label>
                完整接口地址
                <input
                  type="url"
                  value={url}
                  placeholder="https://example.com/v1/embeddings"
                  onChange={(e) => {
                    address(e.target.value);
                    secret("");
                  }}
                />
              </label>
              <label>
                模型名称
                <input
                  value={model}
                  placeholder="填写服务提供的模型标识"
                  onChange={(e) => choose(e.target.value)}
                />
              </label>
              <label>
                API 密钥（可选）
                <input
                  type="password"
                  autoComplete="new-password"
                  value={key}
                  placeholder="无需鉴权时留空"
                  onChange={(e) => secret(e.target.value)}
                />
              </label>
              <label>
                查询前缀（可选）
                <input
                  value={prefix}
                  placeholder="仅在模型要求时填写"
                  onChange={(e) => instruct(e.target.value)}
                />
              </label>
            </fieldset>
            <div className="vectorPermission">
              <h3>
                <ShieldCheck /> 外部接口接收的数据
              </h3>
              <p>
                启用后会将本角色全部记忆的标题、关键词、摘要、动态快照、章节标题和正文分批发往上述接口建立索引。此后即使不查询，后台也会自动发送新增或修改的内容。向量查询会发送查询和上下文提示，更新完成前可能漏掉近期变化。服务可能收费。共享库不参与。关闭无法撤回已发送的数据。
              </p>
              <label className="vectorConsent">
                <input
                  type="checkbox"
                  checked={authorized}
                  disabled={busy}
                  onChange={(e) => allow(e.target.checked)}
                />
                允许将上述本库内容及后续查询发往 {url || "所填接口"}
              </label>
            </div>
            <div className="vectorActions">
              <button
                className="panelButton"
                disabled={busy || !url.trim() || !model.trim()}
                onClick={() => act("test")}
              >
                测试连接
              </button>
              <button
                className="primary"
                disabled={busy || !authorized || !url.trim() || !model.trim()}
                onClick={() => act("enable")}
              >
                保存并启用向量
              </button>
            </div>
          </div>
        </details>
        {building && (
          <p className="panelNotice" role="status">
            正在检查接口并建立索引，大库可能需要几分钟。
          </p>
        )}
      </div>
      {confirm && (
        <Modal
          cancel={() => {
            if (!busy) ask(false);
          }}
        >
          <h2>关闭「{role.name}」的向量检索？</h2>
          <p>
            将清除本机保存的接口密钥和向量索引。已经发给接口的数据由服务方处理。
          </p>
          {error && (
            <p className="panelNotice" role="alert">
              {error}
            </p>
          )}
          <footer className="panelSubmit">
            <button
              className="panelButton"
              disabled={busy}
              onClick={() => ask(false)}
            >
              取消
            </button>
            <button
              className="panelDanger"
              disabled={busy}
              onClick={() => act("disable")}
            >
              确认关闭并清除
            </button>
          </footer>
        </Modal>
      )}
    </>
  );
}
