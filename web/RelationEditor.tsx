import { useState } from "react";
import { Minus, Plus } from "lucide-react";
import {
  changes,
  relationFields,
  relationKeys,
  type Doc,
  type RelationField,
  type Row,
} from "./data";
import { Modal, SearchInput } from "./PanelUI";

export function RelationEditor({
  doc,
  nodes,
  cancel,
  apply,
}: {
  doc: Doc;
  nodes: Row[];
  cancel: () => void;
  apply: (value: Doc) => void;
}) {
  const [value, setValue] = useState(doc);
  const [field, setField] = useState<RelationField>("updates");
  const [query, search] = useState("");
  const term = query.trim().toLowerCase();
  const options = relationKeys.filter(
    (key) => key !== "succeeds_topic" || doc.layer === "L_topic",
  );
  const used = new Set(value[field].map(({ id }) => id));
  const matches = nodes.filter(
    (n) =>
      n.id !== doc.id &&
      !used.has(n.id) &&
      (field !== "succeeds_topic" || n.layer === "L_topic") &&
      (n.title + " " + n.path + " " + n.id).toLowerCase().includes(term),
  );
  const hasEdges = relationKeys.some((key) => value[key].length > 0);
  return (
    <Modal className="relationEditor" cancel={cancel}>
      <h2>编辑关系</h2>
      <p className="relationSource">「{doc.title}」指向以下记忆。</p>
      {hasEdges ? (
        <div className="relationRows">
          {relationKeys.flatMap((key) =>
            value[key].map((target) => (
              <div key={key + ":" + target.id}>
                <small>{relationFields[key]}</small>
                <span>
                  {target.title || target.id}
                  {!target.exists && "（未找到）"}
                </span>
                <button
                  aria-label={`移除“${relationFields[key]}”关系 · ${target.title || target.id}`}
                  title="移除关系"
                  onClick={() =>
                    setValue({
                      ...value,
                      [key]: value[key].filter(({ id }) => id !== target.id),
                    })
                  }
                >
                  <Minus />
                </button>
              </div>
            )),
          )}
        </div>
      ) : (
        <p className="relationEmpty">这篇记忆还没有指向其他记忆的关系。</p>
      )}
      <div className="relationPicker">
        <label>
          关系类型
          <select
            value={field}
            onChange={(event) => setField(event.target.value as RelationField)}
          >
            {options.map((key) => (
              <option key={key} value={key}>
                {relationFields[key]}
              </option>
            ))}
          </select>
        </label>
        <SearchInput
          label="查找目标记忆"
          value={query}
          onValueChange={search}
        />
      </div>
      <div
        className="pickerOptions relationMatches"
        aria-label="可添加的目标记忆"
      >
        {!matches.length && <small>没有可添加的匹配记忆。</small>}
        {matches.slice(0, 12).map(({ id, title, path, date }) => (
          <button
            key={id}
            title={path}
            onClick={() =>
              setValue({
                ...value,
                [field]: [...value[field], { id, title, exists: true }],
              })
            }
          >
            <Plus />
            <span>{title}</span>
            {date && <small>{date}</small>}
          </button>
        ))}
        {matches.length > 12 && <small>继续输入可缩小范围。</small>}
      </div>
      <p className="relationHelp">
        指向本文的关系在来源记忆里编辑，正文双链在正文中编辑。
      </p>
      <footer className="panelSubmit">
        <button className="panelButton" onClick={cancel}>
          取消
        </button>
        <button
          className="primary"
          disabled={!Object.keys(changes({ base: doc, value })).length}
          onClick={() => apply(value)}
        >
          应用到草稿
        </button>
      </footer>
    </Modal>
  );
}
