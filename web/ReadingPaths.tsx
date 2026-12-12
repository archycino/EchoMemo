import { useEffect, useState } from "react";
import { api, binding, Failure, type Role } from "./data";
import { Route } from "lucide-react";
import { Modal, PageHeading, PanelState, usePanelToast } from "./PanelUI";
import "./readingPaths.css";

type Options = {
  enabled: boolean;
  minimum: number;
  limit: number;
  revision: number;
  pairs: number;
};

export function ReadingPaths({
  role,
  busy,
  lock,
}: {
  role: Role;
  busy: boolean;
  lock: (value: boolean) => void;
}) {
  const [value, set] = useState<Options>();
  const [error, fail] = useState("");
  const [confirm, ask] = useState(false);
  const [stale, setStale] = useState(false);
  const [refresh, reload] = useState(0);
  const notify = usePanelToast();
  useEffect(() => {
    const controller = new AbortController();
    set(undefined);
    fail("");
    setStale(false);
    ask(false);
    api<Options>("reading-paths", binding(role), controller.signal)
      .then((v) => {
        if (!controller.signal.aborted) set(v);
      })
      .catch((e) => {
        if (!controller.signal.aborted) fail(e.message);
      });
    return () => controller.abort();
  }, [role.library, role.fingerprint, refresh]);
  async function save(change: Partial<Options>, clear = false) {
    if (!value || busy) return;
    const { enabled, minimum, limit, revision } = { ...value, ...change };
    lock(true);
    fail("");
    try {
      const next = await api<Options>("reading-paths/save", {
        ...binding(role),
        enabled,
        minimum,
        limit,
        revision,
        clear,
      });
      set(next);
      ask(false);
      notify(
        clear
          ? "已关闭并清除本角色的学习记录。"
          : next.enabled
            ? "已保存，下次符合条件的精读生效。"
            : "已关闭，保留已有学习记录。",
      );
    } catch (e) {
      if (e instanceof Failure && e.code === "conflict") {
        setStale(true);
        ask(false);
        notify(e.message, "error");
      } else if (clear) {
        fail((e as Error).message);
      } else {
        notify((e as Error).message, "error");
      }
    } finally {
      lock(false);
    }
  }
  return (
    <section className="readingPaths" aria-label="线索学习设置">
      <PageHeading
        title="线索学习"
        icon={Route}
        description="精读后提示过去常接着读的记忆。尚未证实能改善回答。"
        actions={
          <>
            {stale && (
              <button
                className="panelButton"
                disabled={busy}
                onClick={() => reload((n) => n + 1)}
              >
                重新载入
              </button>
            )}
            <span className="panelPill">实验功能</span>
          </>
        }
      />
      {!value && error && (
        <PanelState title="无法读取线索学习设置" error>
          {error}
          <button
            className="panelButton"
            disabled={busy}
            onClick={() => reload(refresh + 1)}
          >
            重新载入
          </button>
        </PanelState>
      )}
      {!value && !error && <PanelState title="正在读取线索学习设置…" loading />}
      {value && (
        <>
          <div className="pathBox">
            <div className="pathRow">
              <div>
                <b>启用线索学习</b>
                <p>
                  仅对「{role.name}
                  」生效。默认关闭，开启后在本机记录阅读顺序。
                </p>
              </div>
              <button
                className="pathSwitch"
                role="switch"
                aria-label="启用线索学习"
                aria-checked={value.enabled}
                disabled={busy || confirm}
                onClick={() => save({ enabled: !value.enabled })}
              >
                <i />
              </button>
            </div>
            <div className="pathRow">
              <div>
                <label htmlFor="pathMin">推荐门槛</label>
                <p>同一方向在多少个不同会话中出现过，才值得提示。</p>
              </div>
              <select
                id="pathMin"
                disabled={busy || confirm}
                value={value.minimum}
                onChange={(e) => save({ minimum: Number(e.target.value) })}
              >
                <option value={2}>至少 2 个会话（推荐）</option>
                <option value={1}>1 个会话即可</option>
              </select>
            </div>
            <div className="pathRow">
              <div>
                <label htmlFor="pathLimit">每次精读后的建议</label>
                <p>
                  可以先积累阅读记录。已有标题不重复提示，也不会自动打开建议。
                </p>
              </div>
              <select
                id="pathLimit"
                disabled={busy || confirm}
                value={value.limit}
                onChange={(e) => save({ limit: Number(e.target.value) })}
              >
                <option value={0}>只学习，不推荐</option>
                <option value={1}>最多 1 篇（推荐）</option>
                <option value={2}>最多 2 篇</option>
              </select>
            </div>
          </div>
          <div className="pathRow pathData">
            <div>
              <b>
                {value.enabled
                  ? value.limit
                    ? "学习和推荐已开启"
                    : "仅学习已开启"
                  : "已关闭"}{" "}
                · 已记录 {value.pairs} 条阅读线索
              </b>
              <p>
                记录保存在角色本地，含会话标识摘要、记忆编号、阅读顺序和权重。关闭后保留，清除后无法撤销。
              </p>
            </div>
            {!confirm && (
              <button
                className="panelDanger"
                disabled={busy}
                onClick={() => {
                  fail("");
                  ask(true);
                }}
              >
                清除学习记录
              </button>
            )}
          </div>
          {confirm && (
            <Modal
              cancel={() => {
                if (!busy) ask(false);
              }}
            >
              <h2>清除「{role.name}」的学习记录？</h2>
              <p>
                将关闭线索学习并清除本角色的阅读线索、去重和推荐记录。重新启用时请使用新会话。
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
                  onClick={() => save({}, true)}
                >
                  确认关闭并清除
                </button>
              </footer>
            </Modal>
          )}
        </>
      )}
    </section>
  );
}
