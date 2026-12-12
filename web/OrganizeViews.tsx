import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import { states, pins, type Row } from "./data";
import { ReadButton } from "./Kind";
import { Dot, Pin } from "./Tree";

const fields = ["importance", "status", "pinned"] as const;
type Field = (typeof fields)[number];
const labels = { importance: "重要度", status: "生命周期", pinned: "常驻" };
const values: Record<Field, string[]> = {
  importance: ["5", "4", "3", "2", "1"],
  status: Object.keys(states),
  pinned: ["core", "pinned", "false"],
};
const names: Record<string, string> = {
  ...states,
  ...pins,
  core: "全文常驻",
  pinned: "概要常驻",
};
export type Filters = Record<Field, string[]>;
export const emptyFilters: Filters = { importance: [], status: [], pinned: [] };
export type Sort = { field: Field; reverse: boolean };
export function customRows(nodes: Row[], filters: Filters, sort: Sort[]) {
  return nodes
    .filter((n) =>
      fields.every(
        (f) => !filters[f].length || filters[f].includes(String(n[f])),
      ),
    )
    .sort((a, b) => {
      for (const { field, reverse } of sort) {
        const order = values[field];
        const delta =
          field === "pinned"
            ? Number(a.pinned === "false") - Number(b.pinned === "false")
            : order.indexOf(String(a[field])) - order.indexOf(String(b[field]));
        if (delta) return reverse ? -delta : delta;
      }
      return (
        b.anchor.localeCompare(a.anchor) ||
        a.title.localeCompare(b.title, "zh") ||
        a.id.localeCompare(b.id)
      );
    });
}
export function FiltersBar({
  filters,
  set,
  reset,
}: {
  filters: Filters;
  set: (f: Filters) => void;
  reset: () => void;
}) {
  return (
    <div className="filterBar">
      {fields.map((f) => (
        <div key={f} role="group" aria-label={"筛选" + labels[f]}>
          <b>{labels[f]}</b>
          <button
            aria-pressed={!filters[f].length}
            onClick={() => set({ ...filters, [f]: [] })}
          >
            全部
          </button>
          {(f === "importance" ? [...values[f]].reverse() : values[f]).map(
            (v) => {
              const on = filters[f].includes(v);
              return (
                <button
                  key={v}
                  aria-pressed={on}
                  onClick={() =>
                    set({
                      ...filters,
                      [f]: on
                        ? filters[f].filter((x) => x !== v)
                        : [...filters[f], v],
                    })
                  }
                >
                  {names[v] || v}
                </button>
              );
            },
          )}
        </div>
      ))}
      <button className="resetFilters" onClick={reset}>
        重置筛选和排序
      </button>
    </div>
  );
}
export function ColumnTitles({
  custom,
  sort,
  set,
}: {
  custom: boolean;
  sort: Sort[];
  set: (s: Sort[]) => void;
}) {
  return (
    <div className="columnTitles">
      <span>
        {custom
          ? "点击列名排序，再点反向，第三次取消。数字表示优先级。"
          : "主题与记忆"}
      </span>
      <div className="rowFacts">
        {fields.map((f) => {
          if (!custom) return <span key={f}>{labels[f]}</span>;
          const index = sort.findIndex((s) => s.field === f),
            current = sort[index];
          const order =
            f === "pinned"
              ? ["全文或概要常驻", "按需"]
              : values[f].map((v) => names[v] || v);
          const direction = (current?.reverse ? order.reverse() : order).join(
            " → ",
          );
          const Icon = !current
            ? ArrowUpDown
            : current.reverse
              ? ArrowUp
              : ArrowDown;
          return (
            <button
              key={f}
              aria-label={"按" + labels[f] + "排序"}
              aria-pressed={!!current}
              title={(current ? "当前顺序 " : "排序顺序 ") + direction}
              onClick={() =>
                set(
                  !current
                    ? [...sort, { field: f, reverse: false }]
                    : current.reverse
                      ? sort.filter((s) => s.field !== f)
                      : sort.map((s) =>
                          s.field === f ? { ...s, reverse: true } : s,
                        ),
                )
              }
            >
              {labels[f]}
              <Icon />
              {current && <b>{index + 1}</b>}
            </button>
          );
        })}
        <span>阅读</span>
      </div>
    </div>
  );
}
export function RowFacts({
  row,
  read,
}: {
  row: Row;
  read: (id: string) => void;
}) {
  return (
    <div className="rowFacts">
      <span
        className="importanceFact"
        data-level={row.importance}
        title={"重要度 " + row.importance + " / 5"}
      >
        <i aria-hidden="true" />
        {row.importance}
      </span>
      <span>
        <Dot status={row.status} />
        {states[row.status]}
      </span>
      <span>
        <Pin pin={row.pinned} />
        {names[row.pinned]}
      </span>
      <ReadButton title={row.title} onClick={() => read(row.id)} />
    </div>
  );
}
