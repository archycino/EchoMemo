import { useEffect, useRef, useState } from "react";
import { Check, Download, RefreshCw } from "lucide-react";
import { api } from "./data";
import { PageHeading, PanelState } from "./PanelUI";

type Status = {
  enabled: boolean;
  current: string;
  checking?: boolean;
  checked?: boolean;
  candidate?: Candidate;
  phase?: "preparing" | "switching" | "error" | "done";
  message?: string;
  job?: string;
};
type Candidate = { version: string; notes: string } & (
  | { key: string; fullPackage?: never }
  | { fullPackage: string; key?: never }
);

function running(status?: Status) {
  return status?.phase === "preparing" || status?.phase === "switching";
}

export function useUpdateStatus(visible: boolean) {
  const [status, setStatus] = useState<Status>();
  const pageVersion = useRef<string | undefined>(undefined);
  const active = running(status);
  useEffect(() => {
    // Read the daemon's local result on mount, even when Settings has never been opened.
    const controller = new AbortController();
    let timer: number;
    let failures = 0;
    async function poll() {
      try {
        const next = await api<Status>("update/status", {}, controller.signal);
        if (controller.signal.aborted) return;
        failures = 0;
        if (next.enabled) pageVersion.current ??= next.current;
        // A newly loaded page is already running the installed version.
        if (next.phase === "done" && pageVersion.current === next.current) {
          next.phase = undefined;
        }
        setStatus(next);
        if (!running(next) && !next.checking) return;
      } catch {
        // A restart briefly removes the listener.
        if (controller.signal.aborted || !active) return;
        if (++failures >= 60) {
          setStatus(
            (old) =>
              old && {
                ...old,
                phase: "error",
                message: "暂时无法重新连接，请从桌面打开工作台并查看后台日志。",
              },
          );
          return;
        }
      }
      timer = window.setTimeout(poll, 1500);
    }
    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [visible, active]);
  const version = !active && status?.enabled && status.candidate?.version;
  const notice = version ? `发现新版本 ${version}` : undefined;
  return { status, setStatus, notice };
}

export function SoftwareUpdate({
  status,
  setStatus,
  blocked,
}: {
  status: Status;
  setStatus: (value: Status) => void;
  blocked: boolean;
}) {
  const candidate = status.candidate;
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const active = running(status);
  async function request(key?: string) {
    setPending(true);
    setError("");
    try {
      if (key) {
        const result = await api<Pick<Status, "job" | "phase" | "message">>(
          "update/apply",
          { key },
        );
        setStatus({ enabled: true, current: status.current, ...result });
      } else {
        const result = await api<Candidate | { version?: never }>("update/check");
        setStatus({
          enabled: true,
          current: status.current,
          candidate: result.version ? result : undefined,
          checked: true,
        });
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "暂时无法检查更新。");
    } finally {
      setPending(false);
    }
  }
  return (
    <section
      className="settingsWrap softwareUpdate"
      aria-labelledby="update-title"
    >
      <PageHeading
        id="update-title"
        title="软件更新"
        icon={Download}
        description={"当前版本 " + status.current + " · Windows x64"}
        actions={
          <button
            className="primary"
            disabled={pending || active || status.checking}
            onClick={() => void request()}
          >
            <RefreshCw />
            检查更新
          </button>
        }
      />
      <div aria-live="polite">
        {status.phase === "error" && candidate && !pending && (
          <p role="alert">{status.message}</p>
        )}
        {pending || active || (status.checking && status.phase !== "done") ? (
          <PanelState
            title={active ? status.message || "正在更新" : "正在联系 GitHub"}
            loading
          />
        ) : error ? (
          <PanelState title={error} error />
        ) : candidate ? (
          <PanelState icon={Download} title={"发现新版本 " + candidate.version}>
            {candidate.notes && (
              <p className="updateNotes">{candidate.notes}</p>
            )}
            {candidate.fullPackage ? (
              <p>
                {candidate.fullPackage}{" "}
                <a
                  href={`https://github.com/archycino/echomemo/releases/tag/v${candidate.version}`}
                  target="_blank"
                  rel="noreferrer"
                >
                  查看完整安装包
                </a>
              </p>
            ) : (
              <>
                <p>
                  更新将重启后台，聊天连接会短暂中断。请先保存其他窗口里的编辑，更新后重新连接聊天软件。
                </p>
                {blocked && <p>请先完成当前操作并保存草稿。</p>}
                <button
                  className="primary"
                  disabled={blocked || !candidate.key}
                  onClick={() => void request(candidate.key)}
                >
                  下载并重启
                </button>
              </>
            )}
          </PanelState>
        ) : status.phase === "error" ? (
          <PanelState title={status.message || "上次更新未完成"} error />
        ) : status.phase === "done" ? (
          <PanelState title={status.message || "更新完成"} icon={Check}>
            <button disabled={blocked} onClick={() => window.location.reload()}>
              重新载入工作台
            </button>
          </PanelState>
        ) : status.checked ? (
          <PanelState title="当前已是最新版本" icon={Check} />
        ) : (
          <p>启动时未能确认最新版本。请稍后点击「检查更新」重试。</p>
        )}
      </div>
    </section>
  );
}
