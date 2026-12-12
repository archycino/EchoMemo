import { useMemo } from "react";
import { Disclosure } from "./PanelUI";

function differences(local: string, disk: string) {
  const a = local.split(/\r?\n/),
    b = disk.split(/\r?\n/);
  let start = 0,
    endA = a.length,
    endB = b.length;
  while (start < endA && start < endB && a[start] === b[start]) start++;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA--;
    endB--;
  }
  const width = endB - start + 1;
  const cells = (endA - start + 1) * width;
  if (cells > 1_000_000) return undefined;
  const lengths = new Uint32Array(cells);
  const cell = (i: number, j: number) => (i - start) * width + j - start;
  for (let i = endA - 1; i >= start; i--) {
    for (let j = endB - 1; j >= start; j--) {
      lengths[cell(i, j)] =
        a[i] === b[j]
          ? 1 + lengths[cell(i + 1, j + 1)]
          : Math.max(lengths[cell(i + 1, j)], lengths[cell(i, j + 1)]);
    }
  }
  const lines: { side: "local" | "disk"; number: number; text: string }[] = [];
  let i = start,
    j = start;
  while (i < endA || j < endB) {
    if (i < endA && j < endB && a[i] === b[j]) {
      i++;
      j++;
    } else if (
      i < endA &&
      (j === endB || lengths[cell(i + 1, j)] >= lengths[cell(i, j + 1)])
    ) {
      lines.push({ side: "local", number: i + 1, text: a[i++] });
    } else {
      lines.push({ side: "disk", number: j + 1, text: b[j++] });
    }
  }
  return lines;
}

export function DraftDiff({ local, disk }: { local: string; disk: string }) {
  const lines = useMemo(() => differences(local, disk), [local, disk]);
  if (lines?.length === 0) return null;
  return (
    <Disclosure label="查看正文差异">
      {lines ? (
        <ul className="draftDiff">
          {lines.map((line) => (
            <li key={line.side + line.number} data-side={line.side}>
              <small>
                {line.side === "local" ? "本地草稿" : "磁盘版本"} · 第{" "}
                {line.number} 行
              </small>
              <code>{line.text || "空行"}</code>
            </li>
          ))}
        </ul>
      ) : (
        <p>两份正文的改动较长，请使用下方的并排对照。</p>
      )}
    </Disclosure>
  );
}
