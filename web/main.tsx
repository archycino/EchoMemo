import {
  lazy,
  memo,
  Suspense,
  type ComponentType,
  type ReactNode,
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useMemo,
  useState,
  useRef,
} from "react";
import { createRoot } from "react-dom/client";
import {
  Plus,
  FolderOpen,
  BookOpen,
  CircleHelp,
  Radar,
  Settings,
  Sunrise,
  PanelLeft,
  PanelRight,
  Pencil,
  Eye,
  Check,
  ArrowUpRight,
  ArrowLeft,
  ChevronsUpDown,
  X,
  Columns2,
  ChevronRight,
  Trash2,
  Share2,
  UserRound,
  Network,
  ScrollText,
  Download,
} from "lucide-react";
import { SoftwareUpdate, useUpdateStatus } from "./SoftwareUpdate";
import {
  api,
  Failure,
  themes,
  changes,
  dirty,
  pollPanel,
  pins,
  states,
  relationFields,
  relationKeys,
  type Role,
  type Task,
  type View,
  type Draft,
  type Doc,
  type RelationTarget,
} from "./data";
import { RecallSettings } from "./RecallSettings";
import { ReadingPaths } from "./ReadingPaths";
import { Tree } from "./Tree";
import {
  SharedReader,
  Reader,
  Properties,
  Body,
  EditorialFields,
} from "./Reader";
import "./style.css";
import { SettingsPage, WakeSettings } from "./Selection";
import { RecallLab } from "./RecallLab";
import { TrashDialog } from "./Trash";
import { OrganizePage, type OrganizeTab } from "./OrganizePage";
import { HostConnections } from "./HostConnections";
import { UserGuide } from "./UserGuide";
import { Sharing } from "./Sharing";
import { DraftDiff } from "./DraftDiff";
import { RelationEditor } from "./RelationEditor";
import type { GraphPageProps } from "./GraphPage";

import { Actions, Modal } from "./Actions";
import {
  ConfirmModal,
  PanelState,
  PanelToasts,
  ShareImpact,
  type ShareEffect,
} from "./PanelUI";
const fieldNames: Record<string, string> = {
  title: "标题",
  summary: "摘要",
  group: "分组",
  importance: "重要程度",
  status: "生命周期",
  pinned: "常驻",
  keywords: "关键词",
  glossary_terms: "唤醒关键词",
  topic_ids: "所属主题",
  ...relationFields,
};
const empty: View = { nodes: [], links: [], revision: -1, doc: null };
type Destination = {
  role: Role;
  node?: string;
  restoring?: boolean;
  readFrom?: ReadingSource;
};
type InlineFailure = { draft: Draft; message: string };
type Page =
  "阅读" | "整理" | "图谱" | "召回" | "设置" | "共享阅读" | "使用说明";
type ReadingSource = { page: "整理" | "图谱" | "召回" | "设置"; label: string };
const recallTabs = [
  ["唤醒设置", Sunrise],
  ["召回设置", Settings],
  ["召回测试", Radar],
] as const;
const settingsTabs = [
  ["角色与记忆库", UserRound],
  ["共享管理", Share2],
  ["后台日志", ScrollText],
  ["软件更新", Download],
] as const;
const ServiceLog = lazy(() =>
  import("./ServiceLog").then(({ ServiceLog }) => ({ default: ServiceLog })),
);
const readingKey = "echo.lastReading";
function initialDestination(
  roles: Role[],
  fixedRole?: Role,
): Destination | undefined {
  try {
    const last = JSON.parse(localStorage.getItem(readingKey) || "null");
    const role = roles.find(
      (r) =>
        r.library === last?.library &&
        r.fingerprint &&
        (!fixedRole || r === fixedRole),
    );
    if (role)
      return {
        role,
        node: typeof last.node === "string" ? last.node : undefined,
        restoring: true,
      };
    if (last?.library && !fixedRole) return undefined;
  } catch {
    // A missing or unreadable preference should never prevent opening the panel.
  }
  if (fixedRole) return { role: fixedRole };
  if (roles.length === 1 && roles[0].fingerprint) return { role: roles[0] };
}

// Keep the organizer's scroll and choices when following a reading link.
// Skip rendering the hidden tree on every editor keystroke.
const OrganizerPage = memo(
  function OrganizerPage({
    visible,
    children,
  }: {
    visible: boolean;
    children: ReactNode;
  }) {
    return <div hidden={!visible}>{children}</div>;
  },
  (prev, next) => !prev.visible && !next.visible,
);

// Do not reconcile the mounted reading tree when switching away from it.
const ReadingContent = memo(
  function ReadingContent({
    visible,
    children,
  }: {
    visible: boolean;
    children: ReactNode;
  }) {
    return visible ? children : null;
  },
  (_, next) => !next.visible,
);

function ReadingLayout({
  visible,
  library,
  children,
}: {
  visible: boolean;
  library?: string;
  children: ReactNode;
}) {
  return (
    <div className="layout" style={{ display: visible ? "flex" : "none" }}>
      <ReadingContent key={library} visible={visible}>
        {children}
      </ReadingContent>
    </div>
  );
}

function EchoBrand({ home }: { home: () => void }) {
  const [pulse, setPulse] = useState(0);
  return (
    <button
      type="button"
      className="brand"
      title="唤醒回响"
      onClick={() => {
        setPulse((n) => n + 1);
        home();
      }}
    >
      <svg
        key={pulse}
        className={pulse ? "echoing" : undefined}
        aria-hidden="true"
        viewBox="0 0 256 256"
        fill="none"
        stroke="currentColor"
      >
        <circle
          cx="152.08"
          cy="111.14"
          r="47"
          strokeWidth="5.6"
          opacity=".42"
        />
        <circle
          cx="140.04"
          cy="119.57"
          r="65.5"
          strokeWidth="8.4"
          opacity=".72"
        />
        <circle cx="128" cy="128" r="84" strokeWidth="11.2" />
        <circle cx="128" cy="128" r="84" strokeWidth="6" opacity="0" />
      </svg>
      EchoMemo
    </button>
  );
}

function UnavailableGraph({ retryModule }: { retryModule: () => void }) {
  return (
    <main className="panelLoading" aria-label="图谱">
      <PanelState title="无法打开图谱页面" error>
        <button type="button" className="panelButton" onClick={retryModule}>
          重试
        </button>
      </PanelState>
    </main>
  );
}

function loadGraphPage() {
  return lazy<ComponentType<GraphPageProps & { retryModule: () => void }>>(() =>
    import("./GraphPage").catch(() => ({ default: UnavailableGraph })),
  );
}

let GraphPage = loadGraphPage();

function GraphPane(props: GraphPageProps) {
  const [Page, setPage] = useState(() => GraphPage);
  return (
    <Suspense
      fallback={
        <main className="panelLoading" aria-label="图谱">
          <PanelState title="正在打开图谱…" loading />
        </main>
      }
    >
      <Page
        {...props}
        retryModule={() => {
          GraphPage = loadGraphPage();
          setPage(GraphPage);
        }}
      />
    </Suspense>
  );
}

function App() {
  const [organizerOpened, rememberOrganizer] = useState(false);
  const [organizeTab, setOrganizeTab] = useState<OrganizeTab>("浏览");
  const [recallTab, setRecallTab] =
    useState<(typeof recallTabs)[number][0]>("唤醒设置");
  const [page, setPage] = useState<Page>("阅读");
  const [readingSource, setReadingSource] = useState<ReadingSource>();
  const [settingsTab, setSettingsTab] =
    useState<(typeof settingsTabs)[number][0]>("角色与记忆库");
  const updates = useUpdateStatus(page === "设置");
  const [sharingOpened, openSharing] = useState(false);
  const [completed, setCompleted] = useState(0);
  const writeEpoch = useRef(0);

  const [task, setTask] = useState<Task>();
  const [discard, askDiscard] = useState(false);
  const [saveReview, setSaveReview] = useState<{
    changed: boolean;
    effects: ShareEffect[];
    finish: (confirmed: boolean) => void;
  }>();
  const [theme, setTheme] = useState(() => {
    try {
      return localStorage.getItem("echo.theme") || "paper";
    } catch {
      return "paper";
    }
  });
  const [starting, setStarting] = useState(true);
  const [roles, setRoles] = useState<Role[]>([]),
    [target, setTarget] = useState<Destination>(),
    [pending, setPending] = useState<Destination>();
  const [view, setView] = useState(empty),
    [refresh, reload] = useState(0),
    [error, setError] = useState(""),
    [notice, tell] = useState("");
  const [identityDirty, markIdentity] = useState(false);
  const [wakeDirty, markWake] = useState(false);
  const [guideDirty, markGuide] = useState(false);
  const [shareDirty, markShare] = useState(false);
  const [vectorDirty, markVector] = useState(false);
  const [recallSettingsOpened, openRecallSettings] = useState(false);
  const [settingsSwitch, askSettingsSwitch] = useState<{
    destination: Destination;
    sections: string[];
  }>();
  const [drafts, setDrafts] = useState(new Map<string, Draft>()),
    [busy, setBusy] = useState(false);
  const [left, setLeft] = useState(innerWidth > 850),
    [right, setRight] = useState(innerWidth > 1100),
    [preview, setPreview] = useState(innerWidth > 850);
  const [compare, setCompare] = useState<Doc>();
  const [relationEdit, setRelationEdit] = useState<Draft>();
  const [shrink, askShrink] = useState<{
    draft: Draft;
    destination?: Destination;
  }>();
  const [inlineFailures, setInlineFailures] = useState(
    new Map<string, InlineFailure>(),
  );
  const [trash, setTrash] = useState<Doc>();
  const [trashNotice, tellTrash] = useState<{
    library: string;
    restored: boolean;
  }>();
  const role = target?.role,
    node = view.selected ?? undefined;
  // A successful save can change the document without changing its ID.
  // Do not start another edit from the previous version while the fresh read is pending.
  const [loaded, setLoaded] = useState<{
    target?: Destination;
    refresh: number;
  }>();
  const switching =
    !!target && (loaded?.target !== target || loaded.refresh !== refresh);
  const key = JSON.stringify([role?.library, node]),
    draft = drafts.get(key),
    doc = draft?.value ?? view.doc;
  const inlineFailure = inlineFailures.get(key);
  const settingDrafts = [
    identityDirty ? "角色身份" : "",
    wakeDirty ? "唤醒设置" : "",
    guideDirty ? "整理指南" : "",
    shareDirty ? "共享管理" : "",
    vectorDirty ? "语义搜索" : "",
  ].filter(Boolean);
  function fieldValue(field: string, value: unknown) {
    if (field === "pinned") return pins[value as Doc["pinned"]];
    if (field === "status") return states[value as Doc["status"]];
    if (field === "topic_ids" && Array.isArray(value))
      return (
        value
          .map((id) => view.nodes.find((n) => n.id === id)?.title ?? id)
          .join("、") || "未归类"
      );
    if (Object.hasOwn(relationFields, field))
      return (
        (value as RelationTarget[])
          .map(({ title, id }) => title || id)
          .join("、") || "已清空"
      );
    if (Array.isArray(value)) return value.join("、") || "已清空";
    return String(value) || "已清空";
  }
  const changed = !!draft && dirty(draft),
    conflict =
      !!draft &&
      view.revision >= 0 &&
      draft.base.content_hash !== view.doc?.content_hash;
  const targetData = { library: role?.library, fingerprint: role?.fingerprint };
  useEffect(() => {
    document.documentElement.dataset.theme = Object.hasOwn(themes, theme)
      ? theme
      : "paper";
    try {
      localStorage.setItem("echo.theme", theme);
    } catch {
      /* Keep the current window usable without persistent storage. */
    }
  }, [theme]);
  useEffect(() => {
    api<Role[]>("roles")
      .then((rs) => {
        setRoles(rs);
        const link = new URLSearchParams(window.location.hash.slice(1));
        if (link.has("library") || link.has("fingerprint")) {
          const fixedRole = rs.find(
            (r) =>
              r.fingerprint &&
              r.library === link.get("library") &&
              r.fingerprint === link.get("fingerprint"),
          );
          if (!fixedRole) {
            setError("快捷入口指向的角色已变化，请从已核对的入口重新打开。");
            return;
          }
          setTarget(initialDestination(rs, fixedRole));
        } else {
          setTarget(initialDestination(rs));
        }
      })
      .catch((e) => setError(String(e)))
      .finally(() => setStarting(false));
  }, []);
  const roleEvents = useRef<BroadcastChannel | null>(null);
  useEffect(() => {
    if (typeof BroadcastChannel === "undefined") return;
    const channel = new BroadcastChannel("echomemo.roles");
    roleEvents.current = channel;
    let pending: AbortController | undefined;
    // Only a membership or settings change in another window needs a new list.
    channel.onmessage = () => {
      pending?.abort();
      const request = (pending = new AbortController());
      api<Role[]>("roles", {}, request.signal)
        .then((rs) => {
          if (!request.signal.aborted) setRoles(rs);
        })
        .catch(() => {
          // Keep the last list while the service is unavailable.
        });
    };
    return () => {
      pending?.abort();
      channel.close();
      roleEvents.current = null;
    };
  }, []);
  const library = role?.library;
  // A reload immediately after the switch must reopen the role already shown on screen.
  useLayoutEffect(() => {
    if (!role) return;
    const { library, fingerprint } = role;
    const link = new URLSearchParams(window.location.hash.slice(1));
    if (link.has("library") && link.has("fingerprint")) {
      if (
        link.get("library") !== library ||
        link.get("fingerprint") !== fingerprint
      ) {
        link.set("library", library);
        link.set("fingerprint", fingerprint);
        window.history.replaceState(window.history.state, "", "#" + link);
      }
    }
  }, [role]);
  useEffect(() => {
    if (!role || switching) return;
    const { library } = role;
    function remember() {
      try {
        localStorage.setItem(readingKey, JSON.stringify({ library, node }));
      } catch {
        // Reading still works when browser storage is unavailable.
      }
    }
    remember();
    window.addEventListener("pagehide", remember);
    return () => window.removeEventListener("pagehide", remember);
  }, [role, node, switching]);
  useEffect(() => {
    if (!role) return;
    let revision: number | undefined,
      requested =
        loaded?.target === target ? (view.selected ?? undefined) : target?.node;
    // Keep the last complete view visible until the requested document arrives.
    let directoryRevision = view.revision;
    return pollPanel(async (signal) => {
      try {
        const epoch = writeEpoch.current;
        const next = await api<View>(
          "view",
          {
            library: role!.library,
            fingerprint: role!.fingerprint,
            node: requested,
            directory_revision: directoryRevision,
            revision,
          },
          signal,
        );
        if (signal.aborted) return;
        if (epoch !== writeEpoch.current) return;
        setError("");
        if (
          target?.restoring &&
          requested &&
          revision === undefined &&
          !next.doc
        ) {
          // The saved note disappeared. Let this same library choose its default.
          setTarget({ role: target.role });
          return;
        }
        if (next.revision !== revision) {
          revision = next.revision;
          directoryRevision = next.revision;
          requested = next.selected ?? undefined;
          setView((old) => ({ ...old, ...next }));
          setLoaded({ target, refresh });
        }
      } catch (e) {
        if (!signal.aborted) setError(String(e));
      }
    });
  }, [target, refresh]);
  useEffect(() => {
    if (
      !busy &&
      !identityDirty &&
      !wakeDirty &&
      !guideDirty &&
      !shareDirty &&
      !vectorDirty &&
      !inlineFailures.size &&
      !Array.from(drafts.values()).some(dirty)
    )
      return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = true;
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [
    drafts,
    busy,
    identityDirty,
    wakeDirty,
    guideDirty,
    shareDirty,
    vectorDirty,
    inlineFailures,
  ]);
  function put(d?: Draft) {
    setDrafts((old) => {
      const next = new Map(old);
      if (d) next.set(key, d);
      else next.delete(key);
      return next;
    });
  }
  function retainInline(failure?: InlineFailure) {
    setInlineFailures((old) => {
      if (!failure && !old.has(key)) return old;
      const next = new Map(old);
      if (failure) next.set(key, failure);
      else next.delete(key);
      return next;
    });
  }
  function showReading(from: ReadingSource) {
    setReadingSource(from);
    setPage("阅读");
    if (innerWidth <= 850) {
      setLeft(false);
      setRight(false);
    }
  }
  function go(dest: Destination, keep = false) {
    if (!keep) put();
    setPending(undefined);
    tell("");
    setError("");
    setCompare(undefined);
    if (dest.role !== role) {
      setView(empty);
      setReadingSource(undefined);
      if (page === "共享阅读") setPage("阅读");
    }
    if (dest.readFrom) showReading(dest.readFrom);
    setTarget(dest);
    if (innerWidth <= 850) setLeft(false);
  }
  function navigate(dest: Destination, discardSettings = false) {
    if (busy) return;
    if (dest.role !== role && !discardSettings && settingDrafts.length > 0) {
      askSettingsSwitch({ destination: dest, sections: settingDrafts });
      return;
    }
    if (dest.role === role && dest.node === node && !switching) {
      if (innerWidth <= 850) setLeft(false);
      if (dest.readFrom) showReading(dest.readFrom);
      return;
    }
    if (changed && !switching) setPending(dest);
    else go(dest, switching);
  }
  const open = (id: string) => navigate({ role: role!, node: id });
  function applyRole(next: Role) {
    roleEvents.current?.postMessage("updated");
    setRoles((old) => old.map((r) => (r.library === next.library ? next : r)));
    setTarget({ role: next, node });
  }
  const [shared, setShared] = useState<{
    owner: string;
    id: string;
    from: Page;
  }>();
  function read(id: string, owner?: string) {
    if (owner) {
      setShared({ id, owner, from: page });
      setPage("共享阅读");
      return;
    }
    if (page === "图谱") {
      navigate({ role: role!, node: id, readFrom: { page, label: page } });
      return;
    }
    if (page === "整理" || page === "召回" || page === "设置") {
      const label =
        page === "整理"
          ? organizeTab === "浏览"
            ? "整理浏览"
            : organizeTab
          : page === "召回"
            ? recallTab
            : settingsTab;
      navigate({ role: role!, node: id, readFrom: { page, label } });
    } else open(id);
  }
  async function save(
    candidate = draft,
    {
      inline = false,
      allowShrink = false,
      destination = pending,
    }: {
      inline?: boolean;
      allowShrink?: boolean;
      destination?: Destination;
    } = {},
  ): Promise<void> {
    if (
      !candidate ||
      !dirty(candidate) ||
      busy ||
      switching ||
      candidate.base.content_hash !== view.doc?.content_hash
    )
      return;
    const patch = changes(candidate);
    if (Array.isArray(patch.keywords) && !patch.keywords.length) {
      tell("请至少填写一个关键词。");
      setPending(undefined);
      return;
    }
    setBusy(true);
    if (!inline) tell("");
    if (typeof patch.group === "string") patch.group = patch.group.trim();
    if ("topic_ids" in patch) {
      patch.topics = patch.topic_ids;
      delete patch.topic_ids;
    }
    for (const field of relationKeys)
      if (field in patch)
        patch[field] = candidate.value[field].map(({ id }) => id);
    try {
      const payload = {
        ...targetData,
        node,
        expected_hash: candidate.base.content_hash,
        changes: patch,
        content:
          candidate.value.body === candidate.base.body
            ? undefined
            : candidate.value.body,
        allow_shrink: allowShrink,
      };
      type Saved =
        | { ok: true; unchanged: true }
        | {
            ok: true;
            unchanged?: false;
            content_hash: string;
            warnings: string[];
            auto_filled: { updated: string };
          }
        | {
            token: string;
            changed: boolean;
            preview: {
              shares: { recipient: string; effect: string; title: string }[];
            };
          };
      let result = await api<Saved>("save", payload);
      while ("preview" in result) {
        const { changed, preview, token } = result;
        const accepted = await new Promise<boolean>((finish) => {
          setSaveReview({ changed, effects: preview.shares, finish });
        });
        if (!accepted) {
          setPending(undefined);
          return;
        }
        result = await api<Saved>("save", { ...payload, token });
      }
      if (inline) {
        retainInline();
        if (result.unchanged) return;
        // A poll started before this write must not replace the new version.
        writeEpoch.current += 1;
        const saved = result;
        const value = {
          ...candidate.value,
          content_hash: saved.content_hash,
          updated: saved.auto_filled.updated,
          warnings: saved.warnings,
        };
        setView((old) => ({
          ...old,
          doc: value,
          nodes: old.nodes.map((n) =>
            n.id === value.id
              ? {
                  ...n,
                  importance: value.importance,
                  status: value.status,
                  pinned: value.pinned,
                  group: value.group,
                }
              : n,
          ),
          links:
            "topics" in patch
              ? [
                  ...old.links.filter(([id]) => id !== value.id),
                  ...value.topic_ids.map((id): [string, string] => [
                    value.id,
                    id,
                  ]),
                ]
              : old.links,
        }));
        return;
      }
      put();
      setCompare(undefined);
      // Ignore a poll that started before this commit.
      writeEpoch.current += 1;
      if (destination) go(destination);
      else reload((x) => x + 1);
      if (
        payload.content !== undefined ||
        ["title", "summary", "keywords", "glossary_terms"].some(
          (k) => k in patch,
        )
      )
        tell(result.unchanged ? "内容没有变化" : "已保存");
    } catch (e) {
      setPending(undefined);
      if (e instanceof Failure && e.code === "journal_shrink" && !inline) {
        askShrink({ draft: candidate, destination });
        return;
      }
      const message = e instanceof Error ? e.message : String(e);
      const changedOnDisk = e instanceof Failure && e.code === "conflict";
      const unknown = e instanceof Failure && e.resultUnknown;
      if (inline) {
        retainInline({
          draft: candidate,
          message: changedOnDisk
            ? "原文已变化。请核对当前属性后重试。"
            : unknown
              ? "保存结果待确认。请核对当前属性。 " + message
              : message,
        });
      } else {
        tell(
          changedOnDisk
            ? "原文已变化，草稿已保留。请核对最新版本。"
            : unknown
              ? "保存结果待确认，草稿已保留。请核对原文。 " + message
              : message,
        );
      }
      if (changedOnDisk || unknown) reload((x) => x + 1);
    } finally {
      setBusy(false);
    }
  }
  const shortcutBlocked = !!(
    pending ||
    settingsSwitch ||
    compare ||
    busy ||
    task ||
    shrink ||
    trash
  );
  const handleShortcut = useEffectEvent((e: KeyboardEvent) => {
    const opened = document.querySelector("dialog[open]");
    if (e.isComposing) return;
    if (
      (e.ctrlKey || e.metaKey) &&
      !e.altKey &&
      e.key.toLowerCase() === "s" &&
      page === "阅读" &&
      draft
    ) {
      e.preventDefault();
      if (!shortcutBlocked && !opened && !e.repeat) void save();
      return;
    }
    if (shortcutBlocked || discard || e.defaultPrevented || opened) return;
    if (
      (e.ctrlKey || e.metaKey) &&
      !e.altKey &&
      e.key.toLowerCase() === "k" &&
      page === "阅读" &&
      role
    ) {
      e.preventDefault();
      setLeft(true);
      if (innerWidth <= 850) setRight(false);
      requestAnimationFrame(() => document.getElementById("filter")?.focus());
    }
    if (e.key === "Escape" && innerWidth <= 850) {
      setLeft(false);
      setRight(false);
    }
  });
  useEffect(() => {
    const keys = (e: KeyboardEvent) => handleShortcut(e);
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, []);
  const savedIds = new Set<string>();
  for (const [k, d] of drafts)
    if (JSON.parse(k)[0] === role?.library && dirty(d)) savedIds.add(d.base.id);
  const roleLabels = useMemo(() => {
    const names = new Set<string>();
    const keys = new Set<string>();
    const duplicates = new Set<string>();
    for (const r of roles) {
      const key = `${r.environment}/${r.profile}`;
      if (names.has(r.name)) duplicates.add(r.name);
      if (keys.has(key)) duplicates.add(key);
      names.add(r.name);
      keys.add(key);
    }
    return roles.map((r) => {
      const key = `${r.environment}/${r.profile}`;
      const detail = duplicates.has(key)
        ? r.memory_path.replace(/[\\/]Memory$/, "")
        : key;
      return {
        detail,
        name: duplicates.has(r.name) ? `${r.name} · ${detail}` : r.name,
      };
    });
  }, [roles]);
  const select = (
    <select
      aria-label="切换角色"
      disabled={busy}
      value={role?.library || ""}
      onChange={(e) =>
        navigate({ role: roles.find((r) => r.library === e.target.value)! })
      }
    >
      <option value="" disabled>
        选择角色
      </option>
      {roles.map((r, i) => (
        <option key={r.library} disabled={!r.fingerprint} value={r.library}>
          {roleLabels[i].name}
          {!r.fingerprint ? "（不可用）" : ""}
        </option>
      ))}
    </select>
  );
  useEffect(() => {
    if (notice !== "已保存" && notice !== "已创建") return;
    const timer = setTimeout(() => tell(""), 2000);
    return () => clearTimeout(timer);
  }, [notice]);
  useEffect(() => {
    if (!trashNotice) return;
    const timer = setTimeout(() => tellTrash(undefined), 5000);
    return () => clearTimeout(timer);
  }, [trashNotice]);
  if (starting) return <div className="empty">正在打开记忆空间…</div>;
  const disk = view.doc;
  return (
    <>
      <header>
        <button
          style={{ visibility: page === "阅读" ? "visible" : "hidden" }}
          aria-label="记忆目录"
          aria-expanded={left}
          onClick={() => {
            setLeft(!left);
            if (innerWidth <= 850) setRight(false);
          }}
        >
          <PanelLeft />
        </button>
        <EchoBrand
          home={() => {
            if (!busy) setPage("阅读");
          }}
        />
        <div className="pageTabs" role="navigation" aria-label="工作台">
          {(
            [
              ["阅读", BookOpen],
              ["整理", FolderOpen],
              ["图谱", Network],
              ["召回", Radar],
              ["设置", Settings],
              ["使用说明", CircleHelp],
            ] as const
          ).map(([name, Icon]) => (
            <button
              key={name}
              className={name === "使用说明" ? "helpTab" : undefined}
              aria-label={name}
              aria-description={name === "设置" ? updates.notice : undefined}
              aria-current={
                (page === "共享阅读" ? "阅读" : page) === name
                  ? "page"
                  : undefined
              }
              disabled={busy || (name === "整理" && (!role || switching))}
              title={
                name === "设置"
                  ? updates.notice
                  : name === "整理" && !role
                    ? "请先在阅读页选择角色"
                    : undefined
              }
              onClick={() => {
                if (name === "整理") rememberOrganizer(true);
                if (name !== "阅读") setReadingSource(undefined);
                setPage(name);
              }}
            >
              <Icon />
              <span className="pageTabLabel">
                {name}
                {name === "设置" && updates.notice && (
                  <i className="updateDot" aria-hidden="true" />
                )}
              </span>
              {((name === "召回" && (wakeDirty || vectorDirty)) ||
                (name === "整理" && guideDirty) ||
                (name === "设置" && (identityDirty || shareDirty))) && (
                <i
                  className="navDraft"
                  title="有未保存的修改"
                  aria-hidden="true"
                />
              )}
            </button>
          ))}
        </div>
        <div
          className="headerRole"
          title={role ? "当前角色 " + role.name : "选择角色"}
        >
          <span className="roleAvatar" aria-hidden="true">
            {role ? Array.from(role.name)[0] : <UserRound />}
          </span>
          <span className="headerRoleName" aria-hidden="true">
            {role?.name || "选择角色"}
          </span>
          <ChevronsUpDown aria-hidden="true" />
          {select}
        </div>
        <HostConnections roles={roles} />
        <div className="palette">
          {Object.entries(themes).map(([id, name]) => (
            <button
              key={id}
              data-theme={id}
              title={name}
              aria-label={name}
              aria-pressed={theme === id}
              onClick={() => setTheme(id)}
            />
          ))}
        </div>
        <label
          className="mobilePalette"
          title={themes[theme as keyof typeof themes]}
        >
          <select
            aria-label="配色主题"
            value={theme}
            onChange={(e) => setTheme(e.target.value)}
          >
            {Object.entries(themes).map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <small className="themeName">
          {themes[theme as keyof typeof themes]}
        </small>
        <button
          style={{ visibility: page === "阅读" ? "visible" : "hidden" }}
          aria-label="记忆属性"
          aria-expanded={right}
          onClick={() => {
            setRight(!right);
            if (innerWidth <= 850) setLeft(false);
          }}
        >
          <PanelRight />
        </button>
      </header>
      {trashNotice && trashNotice.library === library && (
        <div role="status" className="toast">
          {trashNotice.restored ? "已恢复记忆" : "已移入回收站"}
          {!trashNotice.restored &&
            (page !== "整理" || organizeTab !== "回收站") && (
              <button
                disabled={switching}
                onClick={() => {
                  rememberOrganizer(true);
                  setOrganizeTab("回收站");
                  setPage("整理");
                }}
              >
                查看回收站
              </button>
            )}
          <button aria-label="关闭提示" onClick={() => tellTrash(undefined)}>
            <X />
          </button>
        </div>
      )}
      {page === "使用说明" && <UserGuide />}
      {role && organizerOpened && (
        <OrganizerPage
          key={role.library}
          visible={page === "整理" && !switching}
        >
          <OrganizePage
            tab={organizeTab}
            setTab={setOrganizeTab}
            changed={() => reload((n) => n + 1)}
            restored={(id) => {
              go({ role, node: id }, true);
              setPage("阅读");
              tellTrash({ library: role.library, restored: true });
            }}
            {...{ role, view, read, busy }}
            lock={setBusy}
            markGuide={markGuide}
            materialize={(id) => setTask({ kind: "create", virtual: id })}
          >
            <Actions
              read={read}
              role={role}
              view={view}
              task={{ kind: "organize", node: node || "" }}
              completed={completed}
              close={() => setPage("阅读")}
              done={() => {
                setCompleted((n) => n + 1);
                reload((n) => n + 1);
              }}
            />
          </OrganizePage>
        </OrganizerPage>
      )}
      {page === "整理" && switching && (
        <div className="empty">正在打开角色…</div>
      )}
      {page === "图谱" &&
        (role ? (
          <GraphPane
            key={JSON.stringify([role.library, role.fingerprint])}
            library={role.library}
            fingerprint={role.fingerprint}
            directory={!switching && view.revision >= 0 ? view : undefined}
            directoryError={switching ? error : ""}
            onOpen={read}
          />
        ) : (
          <main className="panelLoading" aria-label="图谱">
            <PanelState title="请先选择角色" icon={UserRound}>
              使用顶栏的角色选择器打开记忆库。
            </PanelState>
          </main>
        ))}
      {role && (
        <div className="recallPage" hidden={page !== "召回"}>
          <div
            className="settingsTabs recallTabs"
            role="group"
            aria-label="召回页面"
          >
            {recallTabs.map(([label, Icon]) => (
              <button
                key={label}
                disabled={busy}
                aria-pressed={recallTab === label}
                onClick={() => {
                  if (label === "召回设置") openRecallSettings(true);
                  setRecallTab(label);
                }}
              >
                <Icon />
                {label}
              </button>
            ))}
          </div>
          {recallSettingsOpened && (
            <div className="recallConfigPane" hidden={recallTab !== "召回设置"}>
              <RecallSettings
                key={"recall:" + role.library}
                role={role}
                busy={busy || switching}
                lock={setBusy}
                mark={markVector}
              />
              <ReadingPaths
                key={role.library}
                role={role}
                busy={busy || switching}
                lock={setBusy}
              />
            </div>
          )}
          <div className="recallConfigPane" hidden={recallTab !== "唤醒设置"}>
            <WakeSettings
              key={role.library}
              role={role}
              busy={busy || switching}
              visible={page === "召回" && recallTab === "唤醒设置"}
              mark={markWake}
              lock={setBusy}
              apply={applyRole}
            />
          </div>
          <div className="trialPane" hidden={recallTab !== "召回测试"}>
            <RecallLab
              key={role.library + role.fingerprint}
              {...{ role, read }}
              nodes={view.nodes}
            />
          </div>
        </div>
      )}
      {(role || page === "设置") && (
        <div className="settingsPage" hidden={page !== "设置"}>
          <div
            className="settingsTabs recallTabs settingsNav"
            role="group"
            aria-label="设置页面"
          >
            {settingsTabs.map(([label, Icon]) =>
              label === "软件更新" && !updates.status?.enabled ? null : (
                <button
                  key={label}
                  disabled={busy}
                  aria-pressed={settingsTab === label}
                  aria-description={
                    label === "软件更新" ? updates.notice : undefined
                  }
                  title={label === "软件更新" ? updates.notice : undefined}
                  onClick={() => {
                    if (label === "共享管理") openSharing(true);
                    setSettingsTab(label);
                  }}
                >
                  <Icon />
                  <span>
                    {label}
                    {label === "软件更新" && updates.notice && (
                      <i className="updateDot" aria-hidden="true" />
                    )}
                  </span>
                </button>
              ),
            )}
          </div>
          {role && (
            <div
              className="settingsSection"
              hidden={settingsTab !== "角色与记忆库"}
            >
              <SettingsPage
                key={role.library}
                role={role}
                busy={busy || switching}
                mark={markIdentity}
                apply={applyRole}
                choose={(r) => navigate({ role: r })}
                added={(r) => {
                  roleEvents.current?.postMessage("added");
                  setRoles((old) => [
                    ...old.filter((item) => item.library !== r.library),
                    r,
                  ]);
                }}
                nodes={view.nodes}
                lock={setBusy}
                drafts={savedIds.size}
                deleted={(warning) => {
                  roleEvents.current?.postMessage("removed");
                  const rest = roles.filter((r) => r.library !== role.library);
                  setRoles(rest);
                  setView(empty);
                  setTarget(initialDestination(rest));
                  setDrafts(
                    (old) =>
                      new Map(
                        [...old].filter(
                          ([k]) => JSON.parse(k)[0] !== role.library,
                        ),
                      ),
                  );
                  setInlineFailures(
                    (old) =>
                      new Map(
                        [...old].filter(
                          ([k]) => JSON.parse(k)[0] !== role.library,
                        ),
                      ),
                  );
                  setPending(undefined);
                  setCompare(undefined);
                  setError("");
                  setPage("阅读");
                  tell(
                    warning ||
                      "已删除「" +
                        role.name +
                        "」。" +
                        (!rest.length
                          ? "当前服务已无角色，请用其他角色配置重新启动。"
                          : ""),
                  );
                }}
              />
            </div>
          )}
          {role && sharingOpened && (
            <div
              className="settingsSection"
              hidden={settingsTab !== "共享管理"}
            >
              <div className="sharingPane">
                <Sharing
                  key={role.library}
                  {...{ role, read, busy }}
                  nodes={view.nodes}
                  mark={markShare}
                  lock={setBusy}
                  visible={
                    page === "设置" && settingsTab === "共享管理" && !switching
                  }
                />
              </div>
            </div>
          )}
          {page === "设置" && settingsTab === "后台日志" && (
            <div className="settingsSection">
              <Suspense
                fallback={
                  <div className="settingsWrap">
                    <PanelState title="正在打开后台日志" loading />
                  </div>
                }
              >
                <ServiceLog />
              </Suspense>
            </div>
          )}
          {page === "设置" &&
            settingsTab === "软件更新" &&
            updates.status?.enabled && (
              <div className="settingsSection">
                <SoftwareUpdate
                  status={updates.status}
                  setStatus={updates.setStatus}
                  blocked={
                    busy ||
                    !!settingDrafts.length ||
                    !!inlineFailures.size ||
                    Array.from(drafts.values()).some(dirty)
                  }
                />
              </div>
            )}
          {page === "设置" &&
            !role &&
            settingsTab !== "后台日志" &&
            settingsTab !== "软件更新" && (
              <div className="settingsSection">
                <div className="settingsWrap">
                  <PanelState title="请先选择角色" icon={UserRound}>
                    使用顶栏的角色选择器打开记忆库。
                  </PanelState>
                </div>
              </div>
            )}
        </div>
      )}
      {page === "召回" && !role && (
        <div className="panelLoading">
          <PanelState title="请先选择角色" icon={UserRound}>
            使用顶栏的角色选择器打开记忆库。
          </PanelState>
        </div>
      )}
      {page === "共享阅读" && shared && role && (
        <SharedReader
          key={shared.owner + ":" + shared.id}
          role={role}
          owner={shared.owner}
          id={shared.id}
          open={(id) => setShared({ ...shared, id })}
          back={() => setPage(shared.from)}
        />
      )}
      <ReadingLayout visible={page === "阅读"} library={library}>
        {(left || right) && (
          <button
            className="shade"
            aria-label="关闭侧栏"
            onClick={() => {
              setLeft(false);
              setRight(false);
            }}
          />
        )}
        {left && (
          <aside className="left">
            {role && (
              <>
                <button
                  className="primary newMemory"
                  inert={busy || switching}
                  onClick={() =>
                    setTask({
                      kind: "create",
                      parent: doc?.layer === "L_topic" ? doc.id : undefined,
                    })
                  }
                >
                  <Plus />
                  新建记忆
                </button>
                <Tree
                  role={role}
                  materialize={(virtual) =>
                    setTask({ kind: "create", virtual })
                  }
                  key={role.library}
                  view={view}
                  selected={target?.node ?? node}
                  open={open}
                  drafts={savedIds}
                />
              </>
            )}
            {Array.from(savedIds)
              .filter((id) => !view.nodes.some((n) => n.id === id))
              .map((id) => (
                <button key={id} onClick={() => open(id)}>
                  找回草稿 · {id}
                </button>
              ))}
          </aside>
        )}
        <main aria-busy={switching}>
          {readingSource && (
            <div className="readingOrigin">
              <button
                className="panelButton"
                disabled={busy}
                onClick={() => {
                  setPage(readingSource.page);
                  setReadingSource(undefined);
                }}
              >
                <ArrowLeft /> 返回{readingSource.label}
              </button>
            </div>
          )}
          {error && (
            <div className="readingNotice" role="alert">
              {error}
            </div>
          )}
          {notice && (
            <div
              role="status"
              className={
                notice === "已保存" || notice === "已创建"
                  ? "toast readingNotice"
                  : "readingNotice"
              }
            >
              {notice}
              <button aria-label="关闭提示" onClick={() => tell("")}>
                <X />
              </button>
            </div>
          )}
          {!role ? (
            <div className="empty roleLanding">
              <h1>选择记忆空间</h1>
              {roles.length === 0 && (
                <p>请先启动一个已配置的角色，再重新加载工作台。</p>
              )}
              {roles.map((r, i) => (
                <button
                  key={r.library}
                  disabled={!r.fingerprint}
                  onClick={() => go({ role: r })}
                >
                  <span className="roleLandingMark" aria-hidden="true">
                    {Array.from(r.name)[0]}
                  </span>
                  <span>
                    <b>{r.name}</b>
                    <small>
                      {roleLabels[i].detail}
                      {!r.fingerprint ? " · 不可用" : ""}
                    </small>
                  </span>
                  <ChevronRight />
                </button>
              ))}
            </div>
          ) : !doc ? (
            <div className="paper">
              {view.revision < 0 ? (
                <PanelState title="正在读取记忆…" loading />
              ) : node ? (
                <PanelState title="这篇记忆暂不可读" icon={BookOpen}>
                  可在目录中选择其他记忆。
                </PanelState>
              ) : (
                <PanelState title="记忆库暂无内容" icon={BookOpen}>
                  <button
                    className="primary"
                    disabled={switching || busy}
                    onClick={() => setTask({ kind: "create" })}
                  >
                    <Plus /> 新建第一篇记忆
                  </button>
                </PanelState>
              )}
            </div>
          ) : (
            <>
              <div className="toolbar" inert={switching || busy}>
                <small
                  className="truncate grow"
                  title={role.profile + " / " + doc.rel_path}
                >
                  {doc.layer === "L_topic"
                    ? doc.group
                      ? "主题 / " + doc.group
                      : "主题"
                    : doc.topic_ids
                        .map((id) => view.nodes.find((n) => n.id === id)?.title)
                        .filter(Boolean)
                        .join("、") || "未归类记忆"}
                </small>
                {!draft && (
                  <button
                    className="trashAction"
                    aria-label="移入回收站"
                    title="移入回收站"
                    onClick={() => setTrash(doc)}
                  >
                    <Trash2 />
                  </button>
                )}
                {doc.url && (
                  <a
                    href={doc.url}
                    className="obsidianLink"
                    title="在 Obsidian 打开角色原文"
                    aria-label="在 Obsidian 中打开"
                  >
                    在 Obsidian 中打开
                    <ArrowUpRight />
                  </a>
                )}
                <button
                  className="relationAction"
                  title="编辑关系"
                  aria-label="编辑关系"
                  onClick={() =>
                    setRelationEdit(draft ?? { base: doc, value: doc })
                  }
                >
                  <Network />
                  <span>关系</span>
                </button>
                {!draft ? (
                  <button
                    className="primary"
                    onClick={() => {
                      put({ base: doc, value: doc });
                      tell("");
                    }}
                  >
                    <Pencil />
                    编辑
                  </button>
                ) : (
                  <>
                    <small>{changed ? "未保存" : ""}</small>
                    <button
                      title="分栏预览"
                      aria-label="分栏预览"
                      aria-pressed={preview}
                      onClick={() => setPreview(!preview)}
                    >
                      <Columns2 />
                    </button>
                    <button
                      disabled={busy}
                      onClick={() => {
                        if (changed) askDiscard(true);
                        else {
                          put();
                          tell("");
                        }
                      }}
                    >
                      取消
                    </button>
                    <button
                      className="primary"
                      disabled={!changed || busy || conflict || !disk}
                      onClick={() => save()}
                    >
                      <Check />
                      保存
                    </button>
                  </>
                )}
              </div>
              {conflict && (
                <div className="readingNotice" role="alert">
                  {disk
                    ? "原文已变化。请核对后再保存。"
                    : "原文暂不可用，草稿仍在本窗口，可复制留存。"}
                  {disk && (
                    <button onClick={() => setCompare(disk)}>核对版本</button>
                  )}
                </div>
              )}
              {draft ? (
                <>
                  <EditorialFields
                    key={key}
                    doc={doc}
                    disabled={busy || switching}
                    change={(patch) =>
                      put({ ...draft, value: { ...doc, ...patch } })
                    }
                  />
                  <div className="split">
                    <section>
                      {preview && (
                        <h2>
                          <Pencil />
                          正文编辑
                        </h2>
                      )}
                      <textarea
                        aria-label="Markdown 正文"
                        disabled={busy || switching}
                        spellCheck={false}
                        value={doc.body}
                        onChange={(e) =>
                          put({
                            ...draft,
                            value: { ...doc, body: e.target.value },
                          })
                        }
                      />
                    </section>
                    {preview && (
                      <section>
                        <h2>
                          <Eye />
                          实时预览
                        </h2>
                        <Body
                          text={doc.body}
                          wiki={{
                            targets: doc.wiki_targets,
                            notes: doc.note_refs,
                            open,
                          }}
                        />
                      </section>
                    )}
                  </div>
                </>
              ) : (
                <div className="scroll" key={key}>
                  <Reader doc={doc} view={view} open={open} />
                </div>
              )}
            </>
          )}
        </main>
        {right && doc && (
          <aside className="right" inert={switching || busy}>
            {!draft && inlineFailure && (
              <div className="inlineFailure">
                <PanelState title="属性修改待处理" error>
                  {inlineFailure.message}
                  {Object.entries(changes(inlineFailure.draft)).map(
                    ([field, value]) => (
                      <small key={field}>
                        {fieldNames[field]} · {fieldValue(field, value)}
                      </small>
                    ),
                  )}
                </PanelState>
                <div className="panelSubmit">
                  <button
                    disabled={busy || switching}
                    onClick={() => retainInline()}
                  >
                    放弃
                  </button>
                  <button
                    disabled={busy || switching || !disk}
                    onClick={() => {
                      if (!disk) return;
                      const value = {
                        ...disk,
                        ...changes(inlineFailure.draft),
                      };
                      const next = { base: disk, value };
                      if (dirty(next)) void save(next, { inline: true });
                      else retainInline();
                    }}
                  >
                    核对并重试
                  </button>
                </div>
              </div>
            )}
            <Properties
              key={key}
              view={view}
              open={open}
              doc={doc}
              createTopic={() => setTask({ kind: "create", attach: true })}
              edit={!!draft}
              disabled={busy || switching || (!!inlineFailure && !draft)}
              archive={() => {
                if (draft && changed) {
                  tell("请先保存或取消编辑，再归档主题。");
                  return;
                }
                put();
                setTask({ kind: "organize", node: doc.id, archive: true });
              }}
              change={(patch) => {
                const next = {
                  base: draft?.base ?? doc,
                  value: { ...doc, ...patch },
                };
                if (!draft && !dirty(next)) return;
                if (draft) put(next);
                else if (!inlineFailure) void save(next, { inline: true });
              }}
            />
          </aside>
        )}
      </ReadingLayout>
      {relationEdit && (
        <RelationEditor
          doc={relationEdit.value}
          nodes={view.nodes}
          cancel={() => setRelationEdit(undefined)}
          apply={(value) => {
            put({ ...relationEdit, value });
            tell("");
            setRelationEdit(undefined);
          }}
        />
      )}
      {role && trash && (
        <TrashDialog
          role={role}
          item={trash}
          cancel={() => setTrash(undefined)}
          done={() => {
            setTrash(undefined);
            retainInline();
            go({ role });
            tellTrash({ library: role.library, restored: false });
          }}
        />
      )}
      {role && task && (
        <Actions
          role={role}
          view={view}
          task={task}
          close={() => setTask(undefined)}
          done={(id) => {
            setTask(undefined);
            if (task.kind === "create" && task.attach && doc) {
              const next = {
                base: draft?.base ?? doc,
                value: {
                  ...doc,
                  topic_ids: Array.from(new Set([...doc.topic_ids, id])),
                },
              };
              if (draft) put(next);
              else void save(next, { inline: true });
              return;
            }
            if (task.kind === "create" && task.virtual && page === "整理")
              go(
                { role, node: id, readFrom: { page, label: organizeTab } },
                true,
              );
            else go({ role, node: id }, true);
            if (task.kind === "create") tell("已创建");
          }}
        />
      )}
      {settingsSwitch && (
        <Modal cancel={() => askSettingsSwitch(undefined)}>
          <h2>切换到「{settingsSwitch.destination.role.name}」？</h2>
          <p>
            「{role?.name}」的{settingsSwitch.sections.join("、")}
            尚有未保存的修改。切换角色将放弃这些改动。
          </p>
          <footer className="panelSubmit">
            <button
              className="panelButton"
              onClick={() => askSettingsSwitch(undefined)}
            >
              返回编辑
            </button>
            <button
              className="panelDanger"
              onClick={() => {
                navigate(settingsSwitch.destination, true);
                askSettingsSwitch(undefined);
              }}
            >
              放弃设置并切换
            </button>
          </footer>
        </Modal>
      )}
      {pending && (
        <Modal
          cancel={() => {
            if (!busy) setPending(undefined);
          }}
        >
          <h2>还有未保存的修改</h2>
          <p>「{doc?.title}」的草稿只在当前窗口保留，刷新或关闭后会丢失。</p>
          <footer>
            <button disabled={busy} onClick={() => setPending(undefined)}>
              取消
            </button>
            <button disabled={busy} onClick={() => go(pending)}>
              放弃草稿
            </button>
            <button disabled={busy} onClick={() => go(pending, true)}>
              保留草稿
            </button>
            <button
              className="primary"
              disabled={busy || conflict || !disk}
              onClick={() => save()}
            >
              保存并切换
            </button>
          </footer>
        </Modal>
      )}
      {shrink && draft && (
        <Modal cancel={() => askShrink(undefined)}>
          <h2>确认缩短日记正文？</h2>
          {disk?.content_hash !== shrink.draft.base.content_hash ? (
            <p>原文已变化。请先核对最新版本，再保存草稿。</p>
          ) : (
            <p>这次修改会让日记正文缩短超过 30%。</p>
          )}
          <footer className="panelSubmit">
            <button
              className="panelButton"
              onClick={() => askShrink(undefined)}
            >
              返回编辑
            </button>
            {disk?.content_hash !== shrink.draft.base.content_hash ? (
              disk && (
                <button
                  className="primary"
                  onClick={() => {
                    askShrink(undefined);
                    setCompare(disk);
                  }}
                >
                  核对版本
                </button>
              )
            ) : (
              <button
                className="primary"
                disabled={busy || switching}
                onClick={() => {
                  askShrink(undefined);
                  void save(shrink.draft, {
                    allowShrink: true,
                    destination: shrink.destination,
                  });
                }}
              >
                确认缩短并保存
              </button>
            )}
          </footer>
        </Modal>
      )}
      {saveReview && (
        <ConfirmModal
          title={saveReview.changed ? "重新核对分享范围" : "核对分享范围"}
          confirmLabel="确认并保存"
          cancelLabel="返回修改"
          confirm={() => {
            setSaveReview(undefined);
            saveReview.finish(true);
          }}
          cancel={() => {
            setSaveReview(undefined);
            saveReview.finish(false);
          }}
        >
          {saveReview.effects.length ? (
            <ShareImpact effects={saveReview.effects} />
          ) : (
            <p>这次保存对共享范围没有影响。</p>
          )}
        </ConfirmModal>
      )}
      {discard && (
        <ConfirmModal
          title="放弃这篇记忆的草稿？"
          confirmLabel="放弃草稿"
          cancelLabel="继续编辑"
          danger
          confirm={() => {
            askDiscard(false);
            put();
            tell("");
          }}
          cancel={() => askDiscard(false)}
        >
          <p>本次编辑的正文、属性和关系会一起丢弃。</p>
        </ConfirmModal>
      )}
      {compare && draft && (
        <Modal className="draftCompare" cancel={() => setCompare(undefined)}>
          <h2>核对修改</h2>
          <p>
            继续编辑会保留你改过的属性和正文，其他内容采用磁盘版本。可直接在左侧合并正文。之后仍需点保存。
          </p>
          {compare.content_hash !== disk?.content_hash && (
            <p role="alert">磁盘版本又有变化。草稿仍在，请核对最新版本。</p>
          )}
          <DraftDiff local={draft.value.body} disk={compare.body} />
          <div className="compare">
            {[draft.value, compare].map((v, i) => (
              <section key={i}>
                <h3>{i ? "磁盘版本" : "本地草稿"}</h3>
                {Object.entries(changes({ base: draft.base, value: v })).map(
                  ([k, value]) => (
                    <p key={k}>
                      {fieldNames[k]} · {fieldValue(k, value)}
                    </p>
                  ),
                )}
                {i ? (
                  <pre>{v.body}</pre>
                ) : (
                  <textarea
                    aria-label="合并正文"
                    value={v.body}
                    onChange={(e) =>
                      put({ ...draft, value: { ...v, body: e.target.value } })
                    }
                  />
                )}
              </section>
            ))}
          </div>
          <footer className="panelSubmit">
            <button
              className="panelButton"
              onClick={() => setCompare(undefined)}
            >
              返回
            </button>
            <button
              className="primary"
              disabled={!disk}
              onClick={() => {
                if (compare.content_hash !== disk?.content_hash) {
                  setCompare(disk ?? undefined);
                  return;
                }
                put({
                  base: compare,
                  value: {
                    ...compare,
                    ...changes(draft),
                    body:
                      draft.value.body === draft.base.body
                        ? compare.body
                        : draft.value.body,
                  },
                });
                setCompare(undefined);
                tell("已按核对过的版本继续编辑，请确认后保存。");
              }}
            >
              {compare.content_hash === disk?.content_hash
                ? "继续编辑"
                : "查看最新版本"}
            </button>
          </footer>
        </Modal>
      )}
    </>
  );
}
createRoot(document.getElementById("root")!).render(
  <PanelToasts>
    <App />
  </PanelToasts>,
);
