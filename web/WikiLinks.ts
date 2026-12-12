import type { Link, Parent, Root, Text } from "mdast";
import type { WikiTarget } from "./data";

type Note = { path: string; url: string | null };

export type WikiContext = {
  targets?: WikiTarget[];
  notes?: Note[];
  open?: (id: string) => void;
};

function vaultPath(target: string) {
  if (!target || /^(?:\/|[a-z][\w+.-]*:)/i.test(target)) return "";
  const segments: string[] = [];
  for (const part of target.split("/")) {
    if (part === "..") {
      if (!segments.length) return "";
      segments.pop();
    } else if (part && part !== ".") segments.push(part);
  }
  const path = segments.join("/");
  return !path || /\.md$/i.test(path) ? path : path + ".md";
}

// Only transform Markdown text. Fenced code, inline code, escapes and existing
// Markdown links keep their own meaning.
export function wikiMarkup({ targets, notes }: WikiContext) {
  return (tree: Root, file: { value: unknown }) => {
    const source = String(file.value);
    const memories = new Map(
      targets?.map((target) => [target.reference, target]),
    );
    const vault = new Map(notes?.map(({ path, url }) => [path, url]));

    function expand(node: Text): (Text | Link)[] {
      const start = node.position?.start.offset;
      if (start === undefined) return [node];
      const raw = source.slice(start, node.position?.end.offset);
      const parts: (Text | Link)[] = [];
      let search = 0;
      let cursor = 0;
      for (const match of raw.matchAll(/\[\[([^\[\]\r\n]+)\]\]/g)) {
        const index = node.value.indexOf(match[0], search);
        if (index === -1) continue;
        search = index + match[0].length;
        const absolute = start + match.index;
        if (absolute > 0 && /[!\\]/.test(source[absolute - 1])) continue;
        const [reference, alias] = match[1].split("|", 2);
        const target = reference.split("#", 1)[0].trim().replaceAll("\\", "/");
        if (!target) continue;
        const line = source.slice(
          source.lastIndexOf("\n", absolute - 1) + 1,
          absolute,
        );
        const external =
          /(?<![\w])Obsidian\s*[:：]\s*(?:\[\[[^\[\]]+\]\]\s*(?:[,，、]\s*)?)*$/i.test(
            line,
          );
        const memory = external ? undefined : memories.get(target);
        const note = external ? vault.get(vaultPath(target)) : undefined;
        const label =
          alias?.trim() || memory?.title || target.split("/").at(-1) || target;
        if (cursor < index)
          parts.push({ type: "text", value: node.value.slice(cursor, index) });
        parts.push({
          type: "link",
          url: "#",
          data: {
            hProperties: {
              echoMemory: memory?.id,
              echoNote: note,
              echoWiki: external
                ? "未找到对应的 Obsidian 笔记"
                : "未找到可打开的记忆",
            },
          },
          children: [{ type: "text", value: label }],
        });
        cursor = search;
      }
      if (!parts.length) return [node];
      if (cursor < node.value.length)
        parts.push({ type: "text", value: node.value.slice(cursor) });
      return parts;
    }

    function visit(node: Parent) {
      node.children = node.children.flatMap<Parent["children"][number]>(
        (child) => {
          if (child.type === "text") return expand(child);
          if (
            "children" in child &&
            child.type !== "link" &&
            child.type !== "linkReference"
          )
            visit(child);
          return [child];
        },
      );
    }

    visit(tree);
  };
}
