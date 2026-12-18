export const states = {
  active: "活跃",
  paused: "暂停",
  completed: "已完成",
  archived: "已归档",
};
export const pins = { false: "按需", pinned: "概要", core: "全文" };
export const themes = {
  paper: "宣纸青岚",
  primer: "清墨石板",
  sand: "燕麦暖砂",
  obsidian: "深雾石板",
  pine: "松烟墨青",
};
// Fetch once for navigation, then refresh only while the page is visible.
export function pollPanel(update: (signal: AbortSignal) => Promise<void>) {
  const controller = new AbortController();
  let timer: number | undefined;
  let running = false;
  async function poll() {
    if (running || controller.signal.aborted) return;
    running = true;
    try {
      await update(controller.signal);
    } finally {
      running = false;
      if (!controller.signal.aborted && !document.hidden)
        timer = window.setTimeout(poll, 2500);
    }
  }
  function onVisibility() {
    window.clearTimeout(timer);
    if (!document.hidden) void poll();
  }
  document.addEventListener("visibilitychange", onVisibility);
  void poll();
  return () => {
    document.removeEventListener("visibilitychange", onVisibility);
    window.clearTimeout(timer);
    controller.abort();
  };
}

export type Role = {
  memory_path: string;
  timezone: string;
  library: string;
  fingerprint: string;
  profile: string;
  environment: string;
  name: string;
  user: string;
  opening: string;
  recent_days: number;
  recent_limit: number;
  topic_limit: number;
};
export type Row = {
  importance: number;
  date: string;
  anchor: string;
  id: string;
  title: string;
  path: string;
  group: string;
  status: keyof typeof states;
  pinned: keyof typeof pins;
  layer: string;
};
export const relationFields = {
  updates: "更新了",
  extends: "补充了",
  derives: "依据是",
  caused_by: "起因是",
  succeeds_topic: "承接自",
};
export type RelationField = keyof typeof relationFields;
export const relationKeys = Object.keys(relationFields) as RelationField[];
export type RelationTarget = { id: string; title: string; exists: boolean };
export type WikiTarget = { reference: string; id: string; title: string };
export type Doc = Record<
  | RelationField
  | "updated_by"
  | "extended_by"
  | "derived_from"
  | "causes"
  | "succeeded_by_topic"
  | "wikilinks"
  | "linked_from",
  RelationTarget[]
> &
  Omit<Row, "path" | "anchor"> & {
    rel_path: string;
    body: string;
    summary: string;
    snapshot: string;

    keywords: string[];
    glossary_terms: string[];
    topic_ids: string[];
    content_hash: string;
    updated: string;
    date: string;
    evolution: {
      latest_candidates: { id: string; title: string }[];
      warnings: string[];
    };
    module_label: string;
    url: string | null;
    note_refs: { path: string; url: string | null }[];
    wiki_targets: WikiTarget[];
    warnings: string[];
  };
export type View = {
  dream?: { last_day: string | null; days_ago: number | null; pending: number };
  tokens?: number;
  revision: number;
  selected?: string | null;
  nodes: Row[];
  links: [string, string][];
  doc: Doc | null;
};
export type Draft = { base: Doc; value: Doc };
export type KeywordValues = Pick<Doc, "keywords" | "glossary_terms">;
export type KeywordTag = { text: string; wake: boolean };

// Fold each character independently (final sigma, ß and dotted/dotless I).
// The writer applies Python's canonical normalize_text again before saving.
export function keywordKey(text: string) {
  return Array.from(text.normalize("NFKC").trim(), (char) =>
    char === "ı" ? char : char.toLowerCase().toUpperCase().toLowerCase(),
  ).join("");
}

export function keywordTags({ keywords, glossary_terms }: KeywordValues) {
  const names = new Map<string, KeywordTag>();
  function add(word: string, wake: boolean) {
    const key = keywordKey(word);
    if (!key) return;
    const existing = names.get(key);
    if (!existing) names.set(key, { text: word.trim(), wake });
    else if (wake) existing.wake = true;
  }
  keywords.forEach((word) => add(word, false));
  glossary_terms.forEach((word) => add(word, true));
  return [...names.values()];
}

export function keywordValues(tags: KeywordTag[]): KeywordValues {
  const clean = keywordTags({
    keywords: tags.map((tag) => tag.text),
    glossary_terms: tags.filter((tag) => tag.wake).map((tag) => tag.text),
  });
  return {
    keywords: clean.map((tag) => tag.text),
    glossary_terms: clean.filter((tag) => tag.wake).map((tag) => tag.text),
  };
}

export function changes({ base, value }: Draft) {
  const keys = [
    "title",
    "summary",
    "group",
    "importance",
    "status",
    "pinned",
    "topic_ids",
    ...relationKeys,
  ] as const;
  const patch = Object.fromEntries(
    keys
      .filter((k) => {
        if (Object.hasOwn(relationFields, k)) {
          const ids = (doc: Doc) =>
            doc[k as RelationField].map((target) => target.id).sort();
          return JSON.stringify(ids(base)) !== JSON.stringify(ids(value));
        }
        return JSON.stringify(base[k]) !== JSON.stringify(value[k]);
      })
      .map((k) => [k, value[k]]),
  );
  // Compare what the user actually edited. Merely opening a legacy note (or
  // toggling twice) must not promote wake-only names or reorder its header.
  if (
    base.keywords !== value.keywords ||
    base.glossary_terms !== value.glossary_terms
  ) {
    const tags = keywordTags(value);
    if (JSON.stringify(keywordTags(base)) !== JSON.stringify(tags))
      Object.assign(patch, keywordValues(tags));
  }
  return patch;
}
export function dirty(d: Draft) {
  return d.base.body !== d.value.body || Object.keys(changes(d)).length > 0;
}
export class Failure extends Error {
  constructor(
    public code: string,
    message: string,
    public status?: number,
    public detail?: string,
  ) {
    super(message);
  }

  get resultUnknown() {
    return (
      this.code === "network" ||
      this.code === "invalid_response" ||
      (this.status ?? 0) >= 500
    );
  }
}
const panelErrors: Record<string, string> = {
  binding_unavailable: "当前角色暂不可用，请重新选择角色。",
  conflict: "内容已经变化，请核对最新版本后重试。",
  invalid_arguments: "请检查填写的内容和所选范围。",
  invalid_metadata: "请检查标题、摘要、关键词和日期。",
  invalid_path: "目录或文件名无效，请检查名称。",
  lock_timeout: "记忆库正在处理另一项操作，请稍后重试。",
  not_found: "找不到这篇记忆。请刷新列表后再试。",
  recovery_pending: "记忆库正在恢复上一次修改，请稍后重试。",
  shared_unavailable: "共享记忆暂不可读，请核对授权。",
};
export async function api<T>(
  path: string,
  data: object = {},
  signal?: AbortSignal,
): Promise<T> {
  const body = JSON.stringify(data);
  let res: Response;
  try {
    res = await fetch("./" + path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-EchoMemo-Panel": "1" },
      body,
      signal,
    });
  } catch (e) {
    if (signal?.aborted) throw signal.reason;
    throw new Failure("network", "无法连接工作台服务，请检查连接后重试。");
  }
  const fallback =
    res.status >= 500
      ? "工作台服务暂未返回可用结果，请稍后重试。"
      : "工作台无法完成这项操作，请检查角色和输入内容。";
  let result: unknown;
  try {
    result = await res.json();
  } catch (e) {
    if (signal?.aborted) throw signal.reason;
    throw new Failure(
      res.ok ? "invalid_response" : "http_error",
      res.ok ? "工作台服务返回了空白或无法读取的结果。" : fallback,
      res.status,
    );
  }
  if (!res.ok) {
    const info = result as {
      code?: unknown;
      message?: unknown;
      detail?: unknown;
    } | null;
    const code = typeof info?.code === "string" ? info.code : "http_error";
    const detail = [info?.message, info?.detail].find(
      (value): value is string => typeof value === "string" && value.length > 0,
    );
    const translated =
      detail && /\p{Script=Han}/u.test(detail)
        ? detail
        : panelErrors[code] || fallback;
    throw new Failure(code, translated, res.status, detail);
  }
  if (result === null || typeof result !== "object")
    throw new Failure(
      "invalid_response",
      "工作台服务返回了无法读取的结果。",
      res.status,
    );
  return result as T;
}

export type Binding = Pick<Role, "library" | "fingerprint">;
export function binding(role: Role): Binding {
  return { library: role.library, fingerprint: role.fingerprint };
}
export type Task =
  | { kind: "create"; attach?: boolean; virtual?: string; parent?: string }
  | { kind: "organize"; node: string; archive?: boolean };
