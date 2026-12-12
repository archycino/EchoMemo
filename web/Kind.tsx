import {
  Layers,
  BookOpen,
  FileText,
  Users,
  Folder,
  Database,
} from "lucide-react";
export const kindOf = (layer: string) =>
  layer === "L_topic" ? "主题" : "记忆";
export function Kind({ kind, count }: { kind: string; count?: number }) {
  const Icon =
    kind === "主题"
      ? Layers
      : kind === "记忆"
        ? FileText
        : kind === "角色"
          ? Users
          : kind === "文件夹"
            ? Folder
            : Database;
  return (
    <span className={"kindBadge " + (kind === "主题" ? "topicKind" : "")}>
      <Icon />
      {kind}
      {count !== undefined && " × " + count}
    </span>
  );
}

export function ReadButton({
  title,
  onClick,
}: {
  title: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      className="readRow panelButton"
      aria-label={"阅读「" + title + "」"}
      title="在阅读页打开"
      onClick={onClick}
    >
      <BookOpen />
    </button>
  );
}
