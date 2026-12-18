import { useEffect, useState } from "react";
import { api, binding, Failure, type Role, type Row } from "./data";
import {
  Check,
  Plus,
  UserRound,
  Copy,
  FolderOpen,
  TriangleAlert,
  Trash2,
  Database,
  Sunrise,
} from "lucide-react";
import "./selection.css";
import { Modal, PageHeading, usePanelToast } from "./PanelUI";
import { WakePreview } from "./WakePreview";

const fields = [
  ["recent_days", "近期范围", "天", 1, "按事件日期筛选，日期段取末日。"],
  [
    "recent_limit",
    "近期最多",
    "条",
    0,
    "从新到旧，同日优先重要的记忆。设为 0 可关闭。",
  ],
  [
    "topic_limit",
    "动态主题最多",
    "个",
    0,
    "按热度展开主题。设为 0 时，按需主题只列名称和状态。",
  ],
] as const;
type Field = "name" | "user" | "opening" | (typeof fields)[number][0];
type EditorProps = {
  role: Role;
  busy: boolean;
  lock: (locked: boolean) => void;
  apply: (role: Role) => void;
  mark: (dirty: boolean) => void;
};
type RoleSettingsProps = EditorProps & {
  choose: (role: Role) => void;
  added: (role: Role) => void;
};

function useRoleEditor({ role, lock, apply, mark }: EditorProps) {
  const [draft, setDraft] = useState<Partial<Record<Field, string>>>({});
  const [conflict, review] = useState(false);
  const notify = usePanelToast();
  const get = (key: Field) => draft[key] ?? String(role[key]);
  const changed = (Object.keys(draft) as Field[]).some(
    (key) => get(key) !== String(role[key]),
  );
  useEffect(() => {
    mark(changed);
    return () => mark(false);
  }, [changed, mark]);
  function edit(key: Field, value: string) {
    setDraft((old) => ({ ...old, [key]: value }));
  }
  function restore() {
    setDraft({});
  }
  async function submit(values?: Record<string, string | number>) {
    lock(true);
    try {
      if (values) {
        const saved = await api<Role>("selection", {
          ...binding(role),
          recent_window_days: role.recent_days,
          max_recent_items: role.recent_limit,
          top_k_active_topics: role.topic_limit,
          ...values,
        });
        apply(saved);
        setDraft({});
        notify("已保存，下次唤醒生效。已连接的助手请重新连接。");
      } else {
        const current = (await api<Role[]>("roles")).find(
          (r) => r.library === role.library,
        );
        if (!current?.fingerprint) throw Error("角色暂不可用，请检查配置。");
        apply(current);
        notify("已载入当前设置，保留了你修改的内容，请核对后保存。");
      }
      review(false);
    } catch (e) {
      notify((e as Error).message, "error");
      if (e instanceof Failure && e.code === "conflict") review(true);
    } finally {
      lock(false);
    }
  }
  return { get, edit, restore, submit, changed, conflict };
}

type RoleEditor = ReturnType<typeof useRoleEditor>;
function EditorActions({
  editor,
  busy,
}: {
  editor: RoleEditor;
  busy: boolean;
}) {
  return (
    <div className="selectionActions">
      {editor.changed && (
        <button type="button" disabled={busy} onClick={editor.restore}>
          还原
        </button>
      )}
      {editor.conflict ? (
        <button
          type="button"
          className="primary"
          disabled={busy}
          onClick={() => editor.submit()}
        >
          重新载入设置
        </button>
      ) : (
        <button className="primary" disabled={busy || !editor.changed}>
          <Check />
          保存设置
        </button>
      )}
    </div>
  );
}

export function WakeSettings({
  visible,
  ...props
}: EditorProps & { visible: boolean }) {
  const { role, busy } = props;
  const editor = useRoleEditor(props);
  const { get, edit } = editor;
  return (
    <section className="selection" aria-label="唤醒设置">
      <div className="settingsWrap">
        <PageHeading
          title="唤醒设置"
          icon={Sunrise}
          description="调整助手开始会话时读到的开场白和记忆范围。保存后可在下方核对内容。"
        />
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (busy || !editor.changed || editor.conflict) return;
            void editor.submit({
              opening_note: get("opening"),
              recent_window_days: Number(get("recent_days")),
              max_recent_items: Number(get("recent_limit")),
              top_k_active_topics: Number(get("topic_limit")),
            });
          }}
        >
          <div className="roleGrid">
            <div className="openingFields">
              <h2 id="wake-opening-label">唤醒开场白</h2>
              <textarea
                aria-labelledby="wake-opening-label"
                aria-describedby="wake-opening-help"
                required
                rows={2}
                disabled={busy}
                value={get("opening")}
                onChange={(e) => edit("opening", e.target.value)}
              />
              <small id="wake-opening-help">
                <code>{"{角色名}"}</code> 和 <code>{"{用户称呼}"}</code>{" "}
                取自「角色身份」，可移动或删除。称呼留空时，唤醒会略过默认的称呼句。也可以用第一人称写
                <code>{"我是「{角色名}」。"}</code>
              </small>
              {get("opening") !== role.opening && (
                <small>已保存 {role.opening}</small>
              )}
            </div>
            <div className="wakeFields">
              <h2>
                <Sunrise />
                唤醒规则
              </h2>
              {fields.map(([key, label, unit, min, hint]) => (
                <div className="selectionField" key={key}>
                  <div>
                    <label htmlFor={key}>{label}</label>
                    <small>{hint}</small>
                  </div>
                  <div>
                    <input
                      id={key}
                      type="number"
                      min={min}
                      max={Number.MAX_SAFE_INTEGER}
                      required
                      disabled={busy}
                      value={get(key)}
                      onChange={(e) => edit(key, e.target.value)}
                    />
                    {unit}
                    {get(key) !== String(role[key]) && (
                      <small>已保存 {role[key]}</small>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
          <EditorActions {...{ editor, busy }} />
        </form>
        {visible && <WakePreview role={role} />}
      </div>
    </section>
  );
}

function NewRoleTimezone({ busy }: { busy: boolean }) {
  const [local] = useState(
    () => Intl.DateTimeFormat().resolvedOptions().timeZone,
  );
  const [zone, setZone] = useState(local || "UTC");
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, []);
  let today;
  try {
    today = new Intl.DateTimeFormat("zh-CN", {
      timeZone: zone.trim(),
      dateStyle: "long",
    }).format(now);
  } catch {
    // The input may be only part of a name. The server checks the saved zone.
  }
  return (
    <>
      <label>
        角色时区
        <input
          name="timezone"
          aria-label="角色时区"
          aria-describedby="role-date"
          list="role-timezones"
          value={zone}
          onChange={(e) => setZone(e.target.value)}
          required
          disabled={busy}
          spellCheck={false}
        />
        <small id="role-date" aria-live="polite">
          {!local && "未识别浏览器时区，默认使用 UTC。"}
          {today
            ? `${zone === local ? "按浏览器时区" : "按所选时区"}，今天是 ${today}。请核对记忆日期。`
            : "请选择或填写 IANA 时区名，例如 Asia/Shanghai 或 UTC。"}
        </small>
      </label>
      <datalist id="role-timezones">
        <option value="UTC" />
        {Intl.supportedValuesOf?.("timeZone").map((name) => (
          <option key={name} value={name} />
        ))}
      </datalist>
    </>
  );
}

function RoleSettings({ choose, added, ...props }: RoleSettingsProps) {
  const { role, busy, lock } = props;
  const editor = useRoleEditor(props);
  const { get, edit } = editor;
  const [mode, setMode] = useState<"create" | "attach" | null>(null);
  const attaching = mode === "attach";
  const [createError, fail] = useState("");
  const [created, setCreated] = useState<{ role: Role; attached: boolean }>();
  const notify = usePanelToast();
  function show(mode: "create" | "attach" | null) {
    setMode(mode);
    fail("");
    setCreated(undefined);
  }
  async function add(data: FormData) {
    lock(true);
    fail("");
    setCreated(undefined);
    try {
      const next = await api<Role>(`roles/${mode}`, {
        ...binding(role),
        ...Object.fromEntries(data),
      });
      added(next);
      setMode(null);
      setCreated({ role: next, attached: attaching });
      notify((attaching ? "已接入 " : "已创建 ") + next.name);
    } catch (e) {
      fail((e as Error).message);
    } finally {
      lock(false);
    }
  }
  return (
    <section className="roleSettings" aria-labelledby="role-settings">
      <PageHeading
        id="role-settings"
        title="角色身份"
        icon={UserRound}
        description="设置助手显示的名字和对你的称呼。"
      />
      <div className="settingsBar roleHeader">
        <div className="rolePicker">
          <span className="roleAvatar" aria-hidden="true">
            {Array.from(role.name)[0]}
          </span>
          <div>
            <strong>{role.name}</strong>
            <small>角色时区 · {role.timezone}</small>
          </div>
        </div>
        <div className="folderButtons">
          <button disabled={busy || !!mode} onClick={() => show("attach")}>
            <FolderOpen />
            接入已有库
          </button>
          <button disabled={busy || !!mode} onClick={() => show("create")}>
            <Plus />
            新建角色
          </button>
        </div>
      </div>
      {mode && (
        <Modal
          cancel={() => {
            if (!busy) show(null);
          }}
        >
          <form
            className="identityFields newRole"
            onSubmit={(e) => {
              e.preventDefault();
              if (!busy) void add(new FormData(e.currentTarget));
            }}
          >
            <h2>{attaching ? "接入已有库" : "新建角色"}</h2>
            {attaching ? (
              <>
                <p>接入后可在顶栏切换。记忆保留在原位置，聊天连接保持不变。</p>
                <label>
                  角色库路径
                  <input
                    required
                    autoFocus
                    name="path"
                    disabled={busy}
                    placeholder="粘贴角色文件夹或 config.toml 的完整路径"
                  />
                  <small>
                    请选择已初始化的 EchoMemo 库，文件夹中应有 config.toml 和
                    Memory。
                  </small>
                </label>
              </>
            ) : (
              <>
                <p>
                  新角色保存在 profiles
                  目录中。创建后可在顶栏切换，聊天连接保持不变。
                </p>
                <label>
                  角色标识
                  <input
                    required
                    disabled={busy}
                    name="profile"
                    pattern="[a-zA-Z0-9][a-zA-Z0-9_\-]{0,63}"
                    autoFocus
                  />
                  <small>
                    以字母或数字开头，可以包含下划线或短横线。创建后固定。
                  </small>
                </label>
                <div className="namePair">
                  <label>
                    显示名
                    <input required disabled={busy} name="name" />
                  </label>
                  <label>
                    对你的称呼（可选）
                    <input
                      name="user"
                      disabled={busy}
                      placeholder="留空时由记忆判断"
                    />
                  </label>
                </div>
                <NewRoleTimezone busy={busy} />
                <label>
                  外部笔记库（可选）
                  <input
                    name="vault_dir"
                    disabled={busy}
                    autoComplete="off"
                    spellCheck={false}
                    placeholder="已有笔记文件夹的完整路径"
                  />
                  <small>
                    留空仍可记录引用，暂不检查笔记是否存在或跳转到 Obsidian。
                  </small>
                </label>
              </>
            )}
            {createError && (
              <p className="panelNotice" role="alert">
                {createError}
              </p>
            )}
            <div className="selectionActions">
              <button type="button" disabled={busy} onClick={() => show(null)}>
                取消
              </button>
              <button className="primary" disabled={busy}>
                {attaching ? "接入此库" : "创建角色"}
              </button>
            </div>
          </form>
        </Modal>
      )}
      <form
        className="identityFields"
        onSubmit={(e) => {
          e.preventDefault();
          if (busy || !editor.changed || editor.conflict) return;
          void editor.submit({
            self_name: get("name"),
            user_label: get("user"),
          });
        }}
      >
        <div className="namePair">
          {(["name", "user"] as const).map((key) => (
            <label key={key}>
              {key === "name" ? "显示名" : "对你的称呼"}
              <input
                required={key === "name"}
                disabled={busy}
                placeholder={key === "user" ? "留空时由记忆判断" : undefined}
                value={get(key)}
                onChange={(e) => edit(key, e.target.value)}
              />
              {get(key) !== role[key] && (
                <small>已保存 {role[key] || "未指定"}</small>
              )}
            </label>
          ))}
        </div>
        <EditorActions {...{ editor, busy }} />
      </form>
      {!mode && created && (
        <div className="selectionActions">
          <button
            className="panelButton"
            disabled={busy}
            onClick={() => choose(created.role)}
          >
            {created.attached ? `切换到${created.role.name}` : "切换到新角色"}
          </button>
        </div>
      )}
    </section>
  );
}

export function SettingsPage({
  role,
  nodes,
  drafts,
  busy,
  lock,
  deleted,
  apply,
  mark,
  choose,
  added,
}: RoleSettingsProps & {
  nodes: Row[];
  drafts: number;
  deleted: (warning: string) => void;
}) {
  const [confirm, ask] = useState<string | null>(null),
    [deleteError, report] = useState("");
  async function erase() {
    if (confirm !== role.name || busy) return;
    lock(true);
    report("");
    try {
      const result = await api<{ warning: string }>("roles/delete", {
        ...binding(role),
        name: confirm,
      });
      deleted(result.warning);
    } catch (e) {
      report((e as Error).message);
    } finally {
      lock(false);
    }
  }
  return (
    <section className="selection" aria-label="设置">
      <div className="settingsWrap">
        <RoleSettings {...{ role, choose, added, busy, lock, apply, mark }} />
        <LibraryFolder role={role} busy={busy} />
        <section className="deleteLine" aria-labelledby="delete-memory">
          <div>
            <strong id="delete-memory">
              <TriangleAlert />
              删除整个角色
            </strong>
            <small>
              删除「{role.name}」会永久清除其全部记忆、索引和配置，无法撤销。
            </small>
          </div>
          <button
            className="panelDanger"
            disabled={busy}
            onClick={() => {
              report("");
              ask("");
            }}
          >
            <Trash2 />
            删除角色
          </button>
        </section>
        {confirm !== null && (
          <Modal
            cancel={() => {
              if (!busy) ask(null);
            }}
          >
            <div className="deleteWarning">
              <strong>
                <TriangleAlert />
                高危操作 · 无法撤销
              </strong>
              <h2>永久删除「{role.name}」？</h2>
              <p>请核对将从磁盘删除的记忆库</p>
              <code>{role.memory_path}</code>
              <p>
                将删除 {role.environment}/{role.profile} 的全部记忆（已索引{" "}
                {nodes.length}{" "}
                条）、历史回收原件、变更历史、索引、配置、专属授权，以及当前位置的本机向量密钥和缓存。请先恢复回收站中尚未恢复的篇目，再备份整个角色。
                {drafts > 0 && "另有 " + drafts + " 份未保存草稿会丢失。"}
              </p>
            </div>
            <p>
              独立笔记库、备份和已交付的内容会保留。若这是默认角色，请先改绑其他角色再删除。
            </p>
            <label className="confirmName">
              输入角色名「{role.name}」确认
              <input
                autoComplete="off"
                disabled={busy}
                value={confirm}
                onChange={(e) => ask(e.target.value)}
              />
            </label>
            {deleteError && <p role="alert">{deleteError}</p>}
            <footer>
              <button disabled={busy} onClick={() => ask(null)}>
                取消
              </button>
              <button
                className="dangerAction"
                disabled={busy || confirm !== role.name}
                onClick={erase}
              >
                <Trash2 />
                永久删除
              </button>
            </footer>
          </Modal>
        )}
      </div>
    </section>
  );
}

function LibraryFolder({ role, busy }: { role: Role; busy: boolean }) {
  const notify = usePanelToast();
  async function act(copy: boolean) {
    try {
      if (copy) {
        await navigator.clipboard.writeText(role.memory_path);
        notify("已复制路径");
      } else {
        await api("roles/open-folder", binding(role));
      }
    } catch (e) {
      notify(copy ? "请选中路径手动复制。" : (e as Error).message, "error");
    }
  }
  return (
    <section className="libraryFolder">
      <div>
        <strong>
          <Database />
          记忆库位置
        </strong>
        <code>{role.memory_path}</code>
      </div>
      <div className="folderButtons">
        <button disabled={busy} onClick={() => act(true)}>
          <Copy />
          复制路径
        </button>
        <button disabled={busy} onClick={() => act(false)}>
          <FolderOpen />
          打开目录
        </button>
      </div>
    </section>
  );
}
