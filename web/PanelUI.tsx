import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type ComponentProps,
  type ReactNode,
} from "react";
import {
  CircleAlert,
  CircleCheck,
  LoaderCircle,
  Search,
  X,
  type LucideIcon,
} from "lucide-react";
import {
  keywordTags,
  keywordValues,
  type KeywordValues,
  type KeywordTag,
} from "./data";
import "./panelUI.css";

type Notify = (message: string, tone?: "success" | "error") => void;
const ToastContext = createContext<Notify>(() => {});

export function usePanelToast() {
  return useContext(ToastContext);
}

export function PanelToasts({ children }: { children: ReactNode }) {
  const [notice, setNotice] = useState<{
    message: string;
    tone: "success" | "error";
  }>();
  const notify = useCallback<Notify>((message, tone = "success") => {
    setNotice({ message, tone });
  }, []);
  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(
      () => setNotice((current) => (current === notice ? undefined : current)),
      notice.tone === "error" ? 7000 : 4000,
    );
    return () => window.clearTimeout(timer);
  }, [notice]);
  const Icon = notice?.tone === "error" ? CircleAlert : CircleCheck;
  return (
    <ToastContext.Provider value={notify}>
      {children}
      {notice && (
        <div className="panelToast" data-tone={notice.tone}>
          <Icon aria-hidden="true" />
          <span role={notice.tone === "error" ? "alert" : "status"}>
            {notice.message}
          </span>
          <button
            type="button"
            aria-label="关闭提示"
            onClick={() => setNotice(undefined)}
          >
            <X aria-hidden="true" />
          </button>
        </div>
      )}
    </ToastContext.Provider>
  );
}

const separators = /[,，、\r\n]+/;
type Entry = { tags: KeywordTag[]; text: string; index?: number };

export function KeywordField({
  value,
  change,
}: {
  value: KeywordValues;
  change: (next: KeywordValues) => void;
}) {
  const [entry, setEntry] = useState<Entry>();
  const input = useId(),
    hint = useId();
  const composing = useRef(false);
  const tags = entry?.tags ?? keywordTags(value);
  function apply(items: KeywordTag[]) {
    change(keywordValues(items));
    setEntry(undefined);
  }

  // Project the unfinished edit into the parent draft on every change. Save,
  // Ctrl+S and navigation all see the same data even before the input blurs.
  function type(text: string, split = true) {
    if (entry?.index !== undefined) {
      const index = entry.index;
      change(
        keywordValues(
          tags.map((tag, i) =>
            i === index && text.trim() ? { ...tag, text } : tag,
          ),
        ),
      );
      setEntry({ tags, index, text });
      return;
    }
    const pieces = split ? text.split(separators) : [text];
    const tail = pieces.pop()!;
    const complete = pieces.length
      ? keywordTags(
          keywordValues([
            ...tags,
            ...pieces.map((word) => ({ text: word, wake: false })),
          ]),
        )
      : tags;
    change(keywordValues([...complete, { text: tail, wake: false }]));
    setEntry(tail ? { tags: complete, text: tail } : undefined);
  }
  const handlers = {
    onBlur: () => {
      composing.current = false;
      setEntry(undefined);
    },
    onCompositionStart: () => {
      composing.current = true;
    },
    onCompositionEnd: (event: React.CompositionEvent<HTMLInputElement>) => {
      composing.current = false;
      type(event.currentTarget.value);
    },
    onChange: (event: React.ChangeEvent<HTMLInputElement>) =>
      type(event.currentTarget.value, !composing.current),
    onKeyDown: (event: React.KeyboardEvent<HTMLInputElement>) => {
      if (composing.current || event.nativeEvent.isComposing) return;
      if (event.key === "Enter" || (entry && event.key === "Escape")) {
        event.preventDefault();
        event.stopPropagation();
        if (event.key === "Escape") apply(tags);
        else setEntry(undefined);
      }
    },
  };
  return (
    <div className="wordField">
      <label htmlFor={input}>关键词</label>
      <div>
        <div className="wordTray">
          {tags.map((tag, i) => (
            <span key={i} className={"wordTag" + (tag.wake ? " selected" : "")}>
              {entry?.index === i ? (
                <input
                  {...handlers}
                  className="wordRename"
                  autoFocus
                  aria-label={"重命名 " + tag.text}
                  value={entry.text}
                  onFocus={(e) => e.currentTarget.select()}
                  size={Math.max(5, Math.min(26, entry.text.length * 2))}
                />
              ) : (
                <button
                  type="button"
                  className="wordName"
                  aria-pressed={tag.wake}
                  aria-label={"唤醒时展示 " + tag.text}
                  aria-keyshortcuts="F2"
                  title={
                    tag.text +
                    (tag.wake ? " · 取消唤醒时展示" : " · 唤醒时展示") +
                    " · 双击或按 F2 改名"
                  }
                  onClick={() =>
                    apply(
                      keywordTags(value).map((item) =>
                        item.text === tag.text
                          ? { ...item, wake: !item.wake }
                          : item,
                      ),
                    )
                  }
                  onDoubleClick={() =>
                    setEntry({
                      tags: keywordTags(value),
                      index: i,
                      text: tag.text,
                    })
                  }
                  onKeyDown={(event) => {
                    if (event.key === "F2") {
                      event.preventDefault();
                      setEntry({
                        tags: keywordTags(value),
                        index: i,
                        text: tag.text,
                      });
                    }
                  }}
                >
                  {tag.text}
                </button>
              )}
              <button
                type="button"
                title="移除关键词"
                aria-label={"移除关键词 " + tag.text}
                onClick={() =>
                  apply(
                    keywordTags(value).filter((item) => item.text !== tag.text),
                  )
                }
              >
                <X aria-hidden="true" />
              </button>
            </span>
          ))}
          <input
            {...handlers}
            id={input}
            aria-label="关键词"
            aria-describedby={hint}
            placeholder="添加关键词"
            className="wordAdd"
            autoComplete="off"
            required={!value.keywords.length}
            value={entry?.index === undefined ? (entry?.text ?? "") : ""}
            onPaste={(event) => {
              const pasted = event.clipboardData.getData("text");
              if (!separators.test(pasted)) return;
              event.preventDefault();
              const { value, selectionStart, selectionEnd } =
                event.currentTarget;
              type(
                value.slice(0, selectionStart ?? value.length) +
                  pasted +
                  value.slice(selectionEnd ?? value.length) +
                  ",",
              );
            }}
          />
        </div>
        <small id={hint}>
          回车或逗号添加，单击点亮或关闭「唤醒时展示」，双击改名
        </small>
      </div>
    </div>
  );
}

export function SearchInput({
  label,
  value,
  onValueChange,
  className = "",
  ...input
}: Omit<ComponentProps<"input">, "type" | "value" | "onChange"> & {
  label: string;
  value: string;
  onValueChange: (value: string) => void;
}) {
  const field = useRef<HTMLInputElement>(null);
  return (
    <div className={`panelSearch ${className}`}>
      <Search aria-hidden="true" />
      <input
        {...input}
        ref={field}
        type="search"
        aria-label={label}
        value={value}
        onChange={(e) => onValueChange(e.target.value)}
      />
      {value && (
        <button
          type="button"
          aria-label="清空输入"
          title={`清空${label}`}
          disabled={input.disabled}
          onClick={() => {
            onValueChange("");
            field.current?.focus();
          }}
        >
          <X aria-hidden="true" />
        </button>
      )}
    </div>
  );
}

export function PageHeading({
  title,
  id,
  description,
  icon: Icon,
  actions,
}: {
  title: string;
  id?: string;
  description?: string;
  icon: LucideIcon;
  actions?: ReactNode;
}) {
  return (
    <div className="panelHeading">
      <span className="panelHeadingIcon">
        <Icon aria-hidden="true" />
      </span>
      <div className="panelHeadingText">
        <h2 id={id}>{title}</h2>
        {description && <p>{description}</p>}
      </div>
      {actions && <div className="panelActions">{actions}</div>}
    </div>
  );
}

export function PanelState({
  title,
  children,
  icon: Icon,
  loading = false,
  error = false,
}: {
  title: string;
  children?: ReactNode;
  icon?: LucideIcon;
  loading?: boolean;
  error?: boolean;
}) {
  const Mark = loading ? LoaderCircle : error ? CircleAlert : Icon;
  return (
    <div
      className="panelState"
      data-loading={loading}
      role={error ? "alert" : loading ? "status" : undefined}
    >
      {Mark && (
        <span className="panelHeadingIcon">
          <Mark aria-hidden="true" />
        </span>
      )}
      <div>
        <strong>{title}</strong>
        {children && <div className="panelStateDetail">{children}</div>}
      </div>
    </div>
  );
}

export function Disclosure({
  label,
  children,
  className = "",
  open,
}: {
  label: ReactNode;
  children: ReactNode;
  className?: string;
  open?: boolean;
}) {
  return (
    <details className={`panelDisclosure ${className}`} open={open}>
      <summary>{label}</summary>
      <div className="panelDisclosureBody">{children}</div>
    </details>
  );
}

export function Modal({
  children,
  cancel,
  label,
  className,
}: {
  children: ReactNode;
  cancel: () => void;
  label?: string;
  className?: string;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const name = useId();
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (!label) {
      const heading = dialog.querySelector("h2");
      if (heading) {
        heading.id ||= name;
        dialog.setAttribute("aria-labelledby", heading.id);
      }
    }
    dialog.showModal();
    return () => dialog.close();
  }, [label, name]);
  return (
    <dialog
      ref={ref}
      aria-label={label}
      className={className}
      onCancel={(e) => {
        e.preventDefault();
        e.stopPropagation();
        cancel();
      }}
    >
      {children}
    </dialog>
  );
}

export function ConfirmModal({
  title,
  children,
  confirmLabel,
  cancelLabel = "取消",
  confirm,
  cancel,
  danger = false,
}: {
  title: string;
  children?: ReactNode;
  confirmLabel: string;
  cancelLabel?: string;
  confirm: () => void;
  cancel: () => void;
  danger?: boolean;
}) {
  return (
    <Modal className="panelConfirm" cancel={cancel}>
      <h2>{title}</h2>
      <div className="panelConfirmBody">{children}</div>
      <footer className="panelSubmit">
        <button className="panelButton" onClick={cancel}>
          {cancelLabel}
        </button>
        <button
          className={danger ? "panelDanger" : "primary"}
          onClick={confirm}
        >
          {confirmLabel}
        </button>
      </footer>
    </Modal>
  );
}

export type ShareEffect = {
  id?: string;
  recipient: string;
  effect: string;
  title: string;
};

export function ShareImpact({ effects }: { effects: ShareEffect[] }) {
  if (!effects.length) return null;
  return (
    <section className="shareImpact">
      <h3>分享范围变化</h3>
      <ul>
        {effects.map(({ id, recipient, effect, title }) => (
          <li key={JSON.stringify([id, recipient, effect, title])}>
            <span>
              <strong>{recipient}</strong>
              <small>{title}</small>
            </span>
            <span
              className="panelPill"
              data-tone={effect === "新增可读" ? "warning" : undefined}
            >
              {effect}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}
