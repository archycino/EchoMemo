"""Desktop entry point for offline Markdown import and recovery."""

from collections.abc import Callable
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
import tkinter as tk
from tkinter import filedialog, font, messagebox, ttk

from .config import Config, load_config, profile_config_path


def _rebuild(config: Config) -> dict:
    from .modules import load_modules
    from .rebuild_text import rebuild_text

    return rebuild_text(config, load_modules(config))


def _import(source: Path, home: Path, profile: str) -> dict:
    from .import_text import import_text

    return import_text(source, home, "profiles", profile)


def _path(variable: tk.StringVar, prompt: str) -> Path:
    value = variable.get().strip()
    if not value:
        raise ValueError(prompt)
    return Path(value).expanduser().absolute()


def _report(result: dict) -> str:
    lines = [
        f"已索引 {result['indexed']} 篇，含 {result['topics']} 个主题。",
        f"已建立 {result['mounts']} 条主题归属、{result['relations']} 条关系。",
    ]
    if "library_id" in result:
        lines.append(f"新库身份　{result['library_id']}")
    if "backup" in result:
        lines.append("请重新绑定使用此角色的客户端，并重新确认需要的共享授权。")
        if result["backup"]:
            lines.append(f"旧状态备份　{result['backup']}")
        else:
            lines.append("没有旧状态需要备份。")
    elif "config" in result:
        lines.append(f"新角色配置　{result['config']}")
        if "copied" in result:
            lines.insert(0, f"已复制 {result['copied']} 个 Markdown 文件。")
    issues = result["issues"]
    if issues:
        lines.extend(("", f"需要核对的索引问题（{len(issues)} 项）"))
        for issue in issues:
            lines.append(f"{issue['rel_path']}　{issue['code']}　{issue['detail']}")
    else:
        lines.extend(("", "未发现索引问题。"))
    return "\n".join(lines)


class TextWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("EchoMemo · Markdown 导入与重建")
        root.geometry("740x550")
        root.minsize(640, 480)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.inputs: list[ttk.Widget] = []
        self.running = False
        self.status = tk.StringVar(root, "请选择要做的操作。")
        self.config = tk.StringVar(root)
        self.source = tk.StringVar(root)
        self.home = tk.StringVar(root)
        self.profile = tk.StringVar(root)

        frame = ttk.Frame(root, padding=18)
        frame.pack(fill="both", expand=True)
        self.title_font = font.nametofont("TkDefaultFont").copy()
        self.title_font.configure(size=16, weight="bold")
        ttk.Label(frame, text="Markdown 导入与重建", font=self.title_font).pack(anchor="w")
        tabs = ttk.Notebook(frame)
        tabs.pack(fill="x", pady=(14, 12))
        rebuild = ttk.Frame(tabs, padding=14)
        importing = ttk.Frame(tabs, padding=14)
        tabs.add(rebuild, text="重建已有角色")
        tabs.add(importing, text="导入为新角色")
        rebuild.columnconfigure(1, weight=1)
        importing.columnconfigure(1, weight=1)

        self._instructions(
            rebuild,
            "先停用使用该角色的服务和编辑器。Memory 中的 Markdown 原文保留在原位。\n"
            "旧 .data 和库标记会整体备份，使用记录、回收、撤回和指南历史可在旧备份中核对。"
            "重建后须重新绑定客户端和确认共享。",
        )
        self._field(rebuild, 1, "角色配置", self.config, self._choose_config)
        self._button(rebuild, 2, "核对并重建", self.confirm_rebuild)

        self._instructions(
            importing,
            "从 Markdown 目录复制原文，在所选运行根的 profiles 下建立新角色。"
            "已有角色请直接选它的 Memory 目录。原文件保持不变。",
        )
        self._field(importing, 1, "Markdown 目录", self.source, lambda: self._choose_directory(self.source))
        self._field(importing, 2, "运行根目录", self.home, lambda: self._choose_directory(self.home))
        self._field(importing, 3, "角色标识", self.profile)
        ttk.Label(importing, text="1–64 个英文字母、数字、下划线或连字符，以字母或数字开头。").grid(
            row=4, column=1, sticky="w", pady=(0, 4),
        )
        self._button(importing, 5, "核对并导入", self.confirm_import)

        result = ttk.LabelFrame(frame, text="处理结果", padding=8)
        result.pack(fill="both", expand=True)
        ttk.Label(result, textvariable=self.status, wraplength=580).pack(anchor="w", pady=(0, 6))
        body = ttk.Frame(result)
        body.pack(fill="both", expand=True)
        self.output = tk.Text(body, height=5, wrap="word", state="disabled", relief="solid", borderwidth=1)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.output.yview)
        self.output.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.output.pack(side="left", fill="both", expand=True)

    def _instructions(self, panel: ttk.Frame, text: str) -> None:
        ttk.Label(panel, text=text, wraplength=570, justify="left").grid(
            row=0, column=0, columnspan=3, sticky="we", pady=(0, 9),
        )

    def _field(
        self, panel: ttk.Frame, row: int, title: str, value: tk.StringVar, choose: Callable | None = None,
    ) -> None:
        ttk.Label(panel, text=title).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=5)
        entry = ttk.Entry(panel, textvariable=value)
        entry.grid(row=row, column=1, sticky="we", pady=5)
        self.inputs.append(entry)
        if choose is not None:
            button = ttk.Button(panel, text="选择…", command=choose)
            button.grid(row=row, column=2, padx=(8, 0), pady=5)
            self.inputs.append(button)

    def _button(self, panel: ttk.Frame, row: int, title: str, action: Callable) -> None:
        button = ttk.Button(panel, text=title, command=action)
        button.grid(row=row, column=1, columnspan=2, sticky="e", pady=(8, 0))
        self.inputs.append(button)

    def _choose_config(self) -> None:
        value = filedialog.askopenfilename(
            parent=self.root, title="选择已有角色的配置",
            filetypes=[("角色配置", "config.toml"), ("TOML", "*.toml")],
        )
        if value:
            self.config.set(value)

    def _choose_directory(self, variable: tk.StringVar) -> None:
        value = filedialog.askdirectory(parent=self.root, mustexist=True)
        if value:
            variable.set(value)

    def _display(self, status: str, detail: str = "") -> None:
        self.status.set(status)
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.insert("1.0", detail)
        self.output.configure(state="disabled")

    def _confirm(self, title: str, message: str) -> bool:
        return messagebox.askokcancel(
            title, message, icon="warning", default=messagebox.CANCEL, parent=self.root,
        )

    def confirm_rebuild(self) -> None:
        if self.running:
            return
        try:
            path = _path(self.config, "请选择已有角色的 config.toml。")
            config = load_config(path, use_environment=False)
        except (OSError, ValueError) as error:
            self._display("请检查角色配置。", str(error))
            return
        if self._confirm(
            "确认原地重建",
            f"角色　{config.role_key}\nMarkdown 原文　{config.memory.memory_dir}\n"
            f"当前数据目录　{config.data_dir}\n\n"
            "确认已停用此角色的服务和编辑器？\n"
            "旧 .data 和库标记整体备份。使用记录、回收、撤回和指南历史保留在旧备份。"
            "Markdown 原文原地保留。重建后须重新绑定客户端并重新确认共享。",
        ):
            self._run("重建", lambda: _rebuild(config))

    def confirm_import(self) -> None:
        if self.running:
            return
        try:
            source = _path(self.source, "请选择 Markdown 来源目录。")
            home = _path(self.home, "请选择新角色的运行根目录。")
            profile = self.profile.get().strip()
            if not profile:
                raise ValueError("请输入新角色的标识。")
            target = profile_config_path(home, "profiles", profile)
        except (OSError, ValueError) as error:
            self._display("请检查导入选项。", str(error))
            return
        if self._confirm(
            "确认导入新角色",
            f"来源　{source}\n新角色配置　{target}\n\n"
            "将复制 Markdown 到一个全新的角色，来源目录保留。",
        ):
            self._run("导入", lambda: _import(source, home, profile))

    def _run(self, operation: str, action: Callable[[], dict]) -> None:
        self.running = True
        for widget in self.inputs:
            widget.state(["disabled"])
        self._display(f"正在{operation}，请等待完成。")
        done = SimpleQueue()

        def execute() -> None:
            try:
                result = action()
                issues = len(result["issues"])
                suffix = f"，有 {issues} 项需核对。" if issues else "。"
                done.put((f"{operation}完成{suffix}", _report(result)))
            except Exception as error:
                done.put((f"{operation}失败。", str(error) or type(error).__name__))

        Thread(target=execute, name="echomemo-text").start()
        self.root.after(80, self._poll, done)

    def _poll(self, done: SimpleQueue) -> None:
        # Avoid a self-referencing callback that could keep Tk variables alive
        # until garbage collection on a worker thread.
        try:
            status, detail = done.get_nowait()
        except Empty:
            self.root.after(80, self._poll, done)
            return
        self.running = False
        for widget in self.inputs:
            widget.state(["!disabled"])
        self._display(status, detail)

    def close(self) -> None:
        if self.running:
            self.status.set("正在处理文件，完成后即可关闭。")
        else:
            self.root.destroy()


def main() -> None:
    root = tk.Tk()
    TextWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
