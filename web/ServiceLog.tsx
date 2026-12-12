import {
  Fragment,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Download, RefreshCw, ScrollText } from "lucide-react";
import { api, Failure } from "./data";
import { PageHeading, PanelState, usePanelToast } from "./PanelUI";
import "./serviceLog.css";

type Snapshot = { managed: boolean; text: string; truncated: boolean };

export function ServiceLog() {
  const request = useRef<AbortController | null>(null);
  const preview = useRef<HTMLPreElement>(null);
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [pending, setPending] = useState<"read" | "export" | null>("read");
  const [error, setError] = useState("");
  const notify = usePanelToast();
  const lines = useMemo(() => {
    const source = snapshot?.text.trimEnd().split("\n") ?? [];
    return source.map((line, index) => {
      const record =
        /^(\d{4}-\d{2}-\d{2}T\S+ +)(INFO|WARNING|ERROR|CRITICAL)(?= )/.exec(
          line,
        );
      return (
        <Fragment key={index}>
          {record ? (
            <>
              {record[1]}
              <span className="serviceLogLevel" data-level={record[2]}>
                {record[2]}
              </span>
              {line.slice(record[0].length)}
            </>
          ) : (
            line
          )}
          {index < source.length - 1 && "\n"}
        </Fragment>
      );
    });
  }, [snapshot?.text]);
  const load = useCallback(
    async (mode: "read" | "export") => {
      if (request.current) return;
      const controller = new AbortController();
      request.current = controller;
      setPending(mode);
      setError("");
      try {
        const result = await api<Snapshot>(
          "service-log",
          { export: mode === "export" },
          controller.signal,
        );
        if (controller.signal.aborted) return;
        if (mode === "read" || !result.text) {
          setSnapshot(result);
          return;
        }
        const url = URL.createObjectURL(
          new Blob([result.text], { type: "text/plain;charset=utf-8" }),
        );
        const link = document.createElement("a");
        link.href = url;
        const stamp = new Date().toISOString().replace(/[:.]/g, "-");
        link.download = `EchoMemo-service-${stamp}.log`;
        link.click();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
        notify("日志已交给浏览器下载。");
      } catch (failure) {
        if (controller.signal.aborted) return;
        const message =
          failure instanceof Failure && failure.code === "network"
            ? "无法连接后台。可在终端运行 EchoMemo.exe panel logs 查看已保留的日志。"
            : "暂时无法读取后台日志，请稍后重试。";
        if (mode === "export") notify(message, "error");
        else setError(message);
      } finally {
        if (!controller.signal.aborted) {
          request.current = null;
          setPending(null);
        }
      }
    },
    [notify],
  );

  useEffect(() => {
    void load("read");
    return () => {
      request.current?.abort();
      request.current = null;
    };
  }, [load]);

  useEffect(() => {
    if (preview.current)
      preview.current.scrollTop = preview.current.scrollHeight;
  }, [snapshot?.text]);

  return (
    <section className="settingsWrap serviceLog" aria-labelledby="service-log">
      <PageHeading
        id="service-log"
        title="后台日志"
        icon={ScrollText}
        description="查看后台启停和故障记录。同一后台下的角色共用日志。"
        actions={
          <>
            <button
              type="button"
              className="panelButton"
              disabled={!!pending}
              onClick={() => void load("read")}
            >
              <RefreshCw aria-hidden="true" />
              {pending === "read" ? "正在读取…" : "刷新"}
            </button>
            <button
              type="button"
              className="primary"
              disabled={!!pending || !snapshot?.text}
              onClick={() => void load("export")}
            >
              <Download aria-hidden="true" />
              {pending === "export" ? "正在导出…" : "导出日志"}
            </button>
          </>
        }
      />
      {error && (
        <PanelState title="后台日志暂不可读" error>
          {error}
        </PanelState>
      )}
      {!snapshot && pending === "read" && (
        <PanelState title="正在读取日志" loading />
      )}
      {snapshot && !snapshot.managed && (
        <PanelState title="当前以前台方式运行" icon={ScrollText}>
          运行信息可在启动 EchoMemo 的终端查看。
        </PanelState>
      )}
      {snapshot?.managed && !snapshot.text && (
        <PanelState title="暂无后台日志" icon={ScrollText}>
          可稍后刷新查看。
        </PanelState>
      )}
      {snapshot?.text && (
        <div className="serviceLogCard">
          <div className="serviceLogMeta">
            <h3 id="service-log-preview">
              {snapshot.truncated ? "最近的日志" : "已保留的日志"}
            </h3>
            <span>日志时间为 UTC</span>
          </div>
          <pre
            ref={preview}
            className="panelCode"
            aria-labelledby="service-log-preview"
            tabIndex={0}
          >
            {lines}
          </pre>
          <p className="serviceLogHint">
            导出包含当前保留的日志，可发给维护者排查问题。
          </p>
        </div>
      )}
    </section>
  );
}
