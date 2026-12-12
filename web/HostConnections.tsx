import { useEffect, useState } from "react";
import { Plug } from "lucide-react";
import { api, pollPanel, type Role } from "./data";
import "./hostConnections.css";

type Host = {
  name: string;
  version: string;
  role: string;
};
type State = Host[] | "loading" | "unavailable";

function isHost(value: unknown): value is Host {
  if (!value || typeof value !== "object") return false;
  const host = value as Partial<Host>;
  return (
    typeof host.name === "string" &&
    typeof host.version === "string" &&
    typeof host.role === "string"
  );
}

export function HostConnections({ roles }: { roles: Role[] }) {
  const [state, setState] = useState<State>("loading");
  useEffect(() => {
    return pollPanel(async (signal) => {
      try {
        const { hosts } = await api<{ hosts: unknown }>(
          "connections",
          {},
          signal,
        );
        if (!signal.aborted)
          setState(
            Array.isArray(hosts) && hosts.every(isHost) ? hosts : "unavailable",
          );
      } catch {
        if (!signal.aborted) setState("unavailable");
      }
    });
  }, []);

  const hosts = Array.isArray(state) ? state : [];
  const status =
    state === "loading"
      ? "正在查看助手连接"
      : state === "unavailable"
        ? "暂时无法查看助手连接"
        : hosts.length
          ? `当前有 ${hosts.length} 个连接`
          : "当前没有助手接入";
  const grouped = new Map<string, { host: Host; count: number }>();
  for (const host of hosts) {
    const key = JSON.stringify([host.name, host.version, host.role]);
    const existing = grouped.get(key);
    if (existing) existing.count++;
    else grouped.set(key, { host, count: 1 });
  }

  return (
    <>
      <button
        type="button"
        className="hostConnectionsToggle"
        aria-label="助手连接"
        aria-description={status}
        title={status}
        popoverTarget="host-connections"
      >
        <Plug aria-hidden="true" />
        <span className="hostConnectionsLabel">助手连接</span>
        <span
          className="hostConnectionsCount"
          aria-hidden="true"
          data-active={!!hosts.length}
        >
          {hosts.length || <i />}
        </span>
      </button>
      <section
        className="hostConnections"
        id="host-connections"
        aria-label="助手连接"
        popover="auto"
      >
        <h2>助手连接</h2>
        <div aria-live="polite">
          <p>{status}</p>
          {!!grouped.size && (
            <ul>
              {Array.from(grouped, ([key, { host, count }]) => {
                const role = roles.find(
                  (r) => `${r.environment}/${r.profile}` === host.role,
                );
                return (
                  <li key={key}>
                    <div>
                      <strong>{host.name}</strong>
                      {host.version && (
                        <span className="hostConnectionVersion">
                          {host.version}
                        </span>
                      )}
                    </div>
                    <small title={host.role}>
                      {role?.name || host.role}
                      {count > 1 && ` · ${count} 个连接`}
                    </small>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </section>
    </>
  );
}
