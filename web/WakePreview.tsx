import { useEffect, useState } from "react";
import { Copy, RefreshCw } from "lucide-react";
import { api, binding, type Role } from "./data";
import { Disclosure, PanelState } from "./PanelUI";
import { Body } from "./Reader";
import "./wake.css";

const labels = {
  opening: ["开场", "var(--text-3)"],
  core: ["全文常驻", "var(--accent)"],
  topics: ["主题与常驻摘要", "var(--wake-topics)"],
  recent: ["近期记忆", "var(--wake-recent)"],
  glossary: ["唤醒关键词", "var(--wake-glossary)"],
};
type Part = { key: keyof typeof labels; text: string; bytes: number };
const preference = "echo.wakeReference";
const fmt = (n: number) => n.toLocaleString("zh-CN");
function initial() {
  try {
    const n = Number(localStorage.getItem(preference));
    if (Number.isSafeInteger(n) && n > 0) return String(n);
  } catch {}
  return "6000";
}
export function WakePreview({ role }: { role: Role }) {
  const [parts, set] = useState<Part[]>([]),
    [error, fail] = useState(""),
    [version, refresh] = useState(0),
    [limit, change] = useState(initial),
    [notice, tell] = useState("");
  useEffect(() => {
    const c = new AbortController();
    set([]);
    fail("");
    tell("");
    api<Part[]>("briefing", binding(role), c.signal)
      .then((data) => {
        if (!c.signal.aborted) set(data);
      })
      .catch((e) => {
        if (!c.signal.aborted)
          fail(e instanceof SyntaxError ? "请重启本地服务后重试。" : e.message);
      });
    return () => c.abort();
  }, [role.library, role.fingerprint, version]);
  const bytes = parts.reduce((n, p) => n + p.bytes, 0),
    total = Math.ceil(bytes / 3),
    valid = Number.isSafeInteger(+limit) && +limit > 0;
  let cumulative = 0;
  const portions = parts.map((part) => {
    const before = Math.round((100 * cumulative) / bytes);
    cumulative += part.bytes;
    return Math.round((100 * cumulative) / bytes) - before;
  });
  function jump(key: string) {
    const el = document.getElementById("wake-" + key);
    el?.focus({ preventScroll: true });
    el?.scrollIntoView({ block: "start" });
  }
  async function copy() {
    try {
      await navigator.clipboard.writeText(parts.map((p) => p.text).join(""));
      tell("已复制全文");
    } catch {
      const range = document.createRange();
      const body = document.getElementById("wakeBody");
      if (!body) return;
      const details = body.closest("details");
      if (details) details.open = true;
      body.scrollIntoView({ block: "nearest" });
      range.selectNodeContents(body);
      window.getSelection()?.removeAllRanges();
      window.getSelection()?.addRange(range);
      tell("已选中全文，请手动复制");
    }
  }
  return (
    <section className="wake" aria-labelledby="wake-preview">
      <div className="wakeTop">
        <div className="wakeLine wakePreviewTitle">
          <div className="grow">
            <h2 id="wake-preview">唤醒预览</h2>
            <small>按已保存的设置生成 · 与助手收到的正文一致</small>
          </div>
          <button
            className="panelButton"
            title="重新生成预览"
            aria-label="重新生成预览"
            onClick={() => refresh(version + 1)}
          >
            <RefreshCw />
          </button>
          <button className="primary" disabled={!parts.length} onClick={copy}>
            <Copy />
            复制全文
          </button>
        </div>
        {!parts.length ? (
          <PanelState
            title={error ? "无法生成唤醒预览" : "正在生成预览…"}
            error={!!error}
            loading={!error}
          >
            {error}
          </PanelState>
        ) : (
          <>
            <div className="wakeLine">
              <strong>约 {fmt(total)} tokens</strong>
              <label>
                参考预算{" "}
                <input
                  type="number"
                  min="1"
                  value={limit}
                  aria-invalid={!valid}
                  onChange={(e) => {
                    const v = e.target.value;
                    change(v);
                    tell("");
                    if (Number.isSafeInteger(+v) && +v > 0)
                      try {
                        localStorage.setItem(preference, v);
                      } catch {
                        tell("浏览器无法保存参考值");
                      }
                  }}
                />
              </label>
              <small
                className={valid && total > +limit ? "overBudget" : "balance"}
                aria-live="polite"
              >
                {!valid
                  ? "请输入正整数"
                  : total > +limit
                    ? "超出约 " +
                      fmt(total - Number(limit)) +
                      " tokens，仍会完整发送"
                    : total === +limit
                      ? "刚好用满参考预算"
                      : "剩余约 " + fmt(+limit - total) + " tokens"}
              </small>
              {notice && <small role="status">{notice}</small>}
            </div>
            <div
              className="budgetScale"
              title="按 UTF-8 字节估算。参考预算只影响显示，宿主实际用量可能不同。"
            >
              <div className="wakeBar">
                {parts.map((p) => (
                  <button
                    key={p.key}
                    tabIndex={-1}
                    aria-label={"定位" + labels[p.key][0]}
                    title={labels[p.key][0]}
                    style={{ flex: p.bytes, background: labels[p.key][1] }}
                    onClick={() => jump(p.key)}
                  />
                ))}
                {valid && +limit > total && (
                  <span
                    className="unused"
                    style={{ flex: (bytes * (+limit - total)) / total }}
                  />
                )}
              </div>
              {valid && total > +limit && (
                <span
                  className="excess"
                  style={{ left: (100 * +limit) / total + "%" }}
                />
              )}
            </div>
            <div className="wakeLegend">
              {parts.map((p, i) => (
                <button key={p.key} onClick={() => jump(p.key)}>
                  <i style={{ background: labels[p.key][1] }} />
                  {labels[p.key][0]} <small>{portions[i]}%</small>
                </button>
              ))}
            </div>
            <Disclosure className="wakeRules" label="查看选材规则">
              <p>
                全文常驻带原文和主题导航。概要常驻始终带概要。其余未归档主题按热度最多展开{" "}
                {role.topic_limit} 个，其他主题只列名称与状态。
              </p>
              <p>
                {role.recent_limit ? (
                  <>
                    取最近 {role.recent_days} 天内最多 {role.recent_limit}{" "}
                    篇明细，跳过已归档或常驻的记忆。按事件日排序，日期段取末日。没有事件日时才用维护日并标明。
                  </>
                ) : (
                  "当前已关闭近期概要。"
                )}{" "}
              </p>
              <p>
                唤醒关键词来自未归档记忆中点亮的标签。同名只列一次，取消展示仍可按关键词查找。共享内容通过召回查询。参考预算仅用于比较篇幅，按完整文本的
                UTF-8 字节数估算。
              </p>
            </Disclosure>
          </>
        )}
      </div>
      {!!parts.length && (
        <>
          <div className="wakeSections">
            {parts.map((part) => (
              <section key={part.key} id={"wake-" + part.key} tabIndex={-1}>
                <h3>
                  <i style={{ background: labels[part.key][1] }} />
                  {labels[part.key][0]}
                </h3>
                <Body text={part.text} />
              </section>
            ))}
          </div>
          <Disclosure label="查看完整原文">
            <pre className="panelCode" id="wakeBody" aria-label="完整唤醒正文">
              {parts.map((part) => part.text).join("")}
            </pre>
          </Disclosure>
        </>
      )}
    </section>
  );
}
