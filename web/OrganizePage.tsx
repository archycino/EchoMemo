import { lazy, Suspense, useState, type ReactNode } from "react";
import {
  BookOpen,
  ChevronDown,
  GitCompare,
  ListTree,
  ScanSearch,
  Trash2,
} from "lucide-react";
import { PanelState } from "./PanelUI";
import type { Role, View } from "./data";

const HistoryPage = lazy(() =>
  import("./Checks").then((m) => ({ default: m.HistoryPage })),
);
const Inspection = lazy(() =>
  import("./Checks").then((m) => ({ default: m.Inspection })),
);
import TrashPage from "./Trash";
const DreamGuide = lazy(() => import("./DreamGuide"));
const tabs = [
  ["浏览", ListTree],
  ["变更审查", GitCompare],
  ["异常", ScanSearch],
  ["回收站", Trash2],
  ["整理指南", BookOpen],
] as const;
export type OrganizeTab = (typeof tabs)[number][0];
const overviewPreference = "echo.organizeOverviewExpanded";

function Overview({ view, expanded }: { view: View; expanded: boolean }) {
  const total = view.nodes.length;
  const topics = view.nodes.filter((node) => node.layer === "L_topic").length;
  const archived = view.nodes.filter(
    (node) => node.status === "archived",
  ).length;
  const dream = view.dream;
  const lastRun = !dream
    ? "—"
    : dream.days_ago === null
      ? "尚无记录"
      : dream.days_ago === 0
        ? "今天"
        : `${dream.days_ago} 天前`;
  return (
    <div className="dreamOverview" id="organize-overview" hidden={!expanded}>
      <section
        className="overviewCard overviewLibrary"
        aria-labelledby="library-overview"
      >
        <h2 id="library-overview">记忆库</h2>
        <div className="overviewMetrics">
          <dl className="overviewLead">
            <dt>记忆总条数</dt>
            <dd>
              {total.toLocaleString()} <span>条</span>
            </dd>
          </dl>
          <dl className="libraryStats">
            {[
              ["主题", topics],
              ["明细", total - topics],
              ["已归档", archived],
              ["估算 Tokens", view.tokens],
            ].map(([label, value]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{value?.toLocaleString() ?? "—"}</dd>
              </div>
            ))}
          </dl>
        </div>
      </section>
      <section
        className="overviewCard overviewProgress"
        aria-labelledby="progress-overview"
      >
        <h2 id="progress-overview">整理进度</h2>
        <dl className="overviewMetrics">
          <div
            className="overviewLead"
            title="尚未完成整理的新增或修改记忆，按条去重"
          >
            <dt>待整理</dt>
            <dd>
              {dream ? (
                <>
                  {dream.pending.toLocaleString()} <span>条</span>
                </>
              ) : (
                "—"
              )}
            </dd>
          </div>
          <div className="lastOrganized">
            <dt>上次整理</dt>
            <dd>
              {dream?.last_day ? (
                <time dateTime={dream.last_day} title={dream.last_day}>
                  {lastRun}
                </time>
              ) : (
                lastRun
              )}
            </dd>
          </div>
        </dl>
      </section>
    </div>
  );
}

export function OrganizePage({
  tab,
  setTab,
  changed,
  restored,
  role,
  view,
  read,
  children,
  busy,
  lock,
  markGuide,
  materialize,
}: {
  tab: OrganizeTab;
  changed: () => void;
  restored: (id: string) => void;
  setTab: (tab: OrganizeTab) => void;
  role: Role;
  view: View;
  read: (id: string, owner?: string) => void;
  children: ReactNode;
  busy: boolean;
  lock: (locked: boolean) => void;
  markGuide: (dirty: boolean) => void;
  materialize: (id: string) => void;
}) {
  const [guideOpened, openGuide] = useState(tab === "整理指南");
  const [expanded, setExpanded] = useState(() => {
    try {
      return localStorage.getItem(overviewPreference) === "true";
    } catch {
      return false;
    }
  });
  function toggleOverview() {
    const next = !expanded;
    setExpanded(next);
    try {
      localStorage.setItem(overviewPreference, String(next));
    } catch {
      // The overview is still usable without persistent storage.
    }
  }
  return (
    <div className="organizePage">
      <div className="organizeControls">
        <div
          className="settingsTabs organizeTabs"
          role="group"
          aria-label="整理页面"
        >
          {tabs.map(([label, Icon]) => (
            <button
              key={label}
              disabled={busy}
              aria-pressed={tab === label}
              onClick={() => {
                if (label === "整理指南") openGuide(true);
                setTab(label);
              }}
            >
              <Icon />
              {label}
            </button>
          ))}
        </div>
        <div className="overviewControls">
          {!expanded && (
            <div className="overviewSummary">
              <span>
                记忆总数 <strong>{view.nodes.length.toLocaleString()}</strong>
              </span>
              <span>
                待整理{" "}
                <strong>{view.dream?.pending.toLocaleString() ?? "—"}</strong>
              </span>
            </div>
          )}
          <button
            className="overviewToggle"
            aria-expanded={expanded}
            aria-controls="organize-overview"
            onClick={toggleOverview}
          >
            {expanded ? "收起概览" : "展开概览"}
            <ChevronDown />
          </button>
        </div>
      </div>
      <Overview view={view} expanded={expanded} />
      <div className="organizeBrowse" hidden={tab !== "浏览"}>
        {children}
      </div>
      <Suspense
        fallback={
          <div className="panelLoading">
            <PanelState title="正在打开页面…" loading />
          </div>
        }
      >
        {guideOpened && (
          <div className="guidePane" hidden={tab !== "整理指南"}>
            <DreamGuide role={role} lock={lock} mark={markGuide} />
          </div>
        )}
        {tab === "回收站" && (
          <TrashPage
            key={role.fingerprint}
            role={role}
            read={read}
            restored={restored}
          />
        )}
        {tab === "变更审查" && (
          <HistoryPage
            changed={changed}
            key={role.fingerprint}
            role={role}
            read={read}
            nodes={view.nodes}
          />
        )}
        {tab === "异常" && (
          <Inspection
            key={role.fingerprint}
            nodes={view.nodes}
            {...{ role, read, materialize }}
          />
        )}
      </Suspense>
    </div>
  );
}
