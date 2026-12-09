"""Start the Windows desktop interface."""

from __future__ import annotations

import os
import tkinter as tk
from collections.abc import Callable
from datetime import date, timedelta
from functools import partial
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from tkinter import filedialog, messagebox, ttk

from . import ccgp, heimao, intermediary, jiangxi_bidding, jiangxi_emall, xindian
from . import jingdezhen_sunshine
from .collection import CollectionResult, CollectionSettings, run_collection
from .credentials import forget_model_credential, load_saved_model, save_model_credential
from .keywords import load_keywords, save_keywords
from .model import ModelSettings
from .sources import CollectionSource


def _heimao_source(_start: date, _end: date, max_pages: int) -> CollectionSource:
    return CollectionSource(heimao.SOURCE, lambda: heimao.read_notices(heimao.fetch_html, max_pages))


def _source_builders(
    *, stop: Event | None = None, report: Callable[[str], None] = print,
) -> dict[str, Callable[[date, date, int], CollectionSource]]:
    return {
        heimao.SOURCE: _heimao_source,
        xindian.SOURCE: lambda start, _end, max_pages: xindian.source(start, max_pages),
        intermediary.SOURCE: intermediary.source,
        jiangxi_bidding.SOURCE: jiangxi_bidding.source,
        jiangxi_emall.SOURCE: jiangxi_emall.source,
        ccgp.SOURCE: ccgp.source,
        jingdezhen_sunshine.SOURCE: partial(jingdezhen_sunshine.source, stop=stop, report=report),
    }


SOURCE_BUILDERS = _source_builders()


class CollectorWindow(ttk.Frame):
    def __init__(self, root: tk.Tk) -> None:
        super().__init__(root, padding=18)
        self.pack(fill="both", expand=True)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(4, weight=1)
        self.events: Queue[str | CollectionResult | Exception] = Queue()
        self.result: Path | None = None
        self.stop: Event | None = None
        self.closing = False
        self.wait_for_browser_on_close = False
        local_app_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        self.keywords_path = local_app_data / "procurement-notice-collector" / "keywords.txt"
        today = date.today()
        self.source_options = {
            name: (tk.BooleanVar(value=name == heimao.SOURCE), tk.StringVar(value="10"))
            for name in SOURCE_BUILDERS
        }
        self.start_date = tk.StringVar(value=(today - timedelta(days=29)).isoformat())
        self.end_date = tk.StringVar(value=today.isoformat())
        self.output_directory = tk.StringVar(value=str(Path.home() / "Documents" / "公告采集"))
        self.status = tk.StringVar(value="就绪")
        self.model_enabled = tk.BooleanVar(value=True)
        self.model_settings = ModelSettings()
        self.remember_model_key = False

        ttk.Label(self, text="数智与设备采购公告采集", font=("Microsoft YaHei UI", 17, "bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 14)
        )
        ttk.Label(self, textvariable=self.status).grid(row=0, column=0, sticky="e", pady=(0, 14))

        sources = ttk.LabelFrame(self, text="公告来源", padding=12)
        sources.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        sources.columnconfigure(0, weight=1)
        for row, (name, (selected, max_pages)) in enumerate(self.source_options.items()):
            ttk.Checkbutton(sources, text=name, variable=selected).grid(row=row, column=0, sticky="w")
            ttk.Label(sources, text="最多页数").grid(row=row, column=1, padx=(0, 8))
            ttk.Spinbox(sources, from_=1, to=float("inf"), textvariable=max_pages, width=8).grid(row=row, column=2)

        settings = ttk.LabelFrame(self, text="日期和输出", padding=12)
        settings.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        settings.columnconfigure(4, weight=1)
        ttk.Label(settings, text="开始日期").grid(row=0, column=0, sticky="w")
        ttk.Entry(settings, textvariable=self.start_date, width=13).grid(row=0, column=1, padx=8)
        ttk.Label(settings, text="结束日期").grid(row=0, column=2, sticky="w")
        ttk.Entry(settings, textvariable=self.end_date, width=13).grid(row=0, column=3, padx=8)
        ttk.Label(settings, text="YYYY-MM-DD").grid(row=0, column=4, sticky="w")
        ttk.Label(settings, text="输出文件夹").grid(row=1, column=0, sticky="w", pady=(10, 0))
        ttk.Entry(settings, textvariable=self.output_directory).grid(
            row=1, column=1, columnspan=4, sticky="ew", padx=8, pady=(10, 0)
        )
        ttk.Button(settings, text="选择文件夹…", command=self._choose_directory).grid(
            row=1, column=5, pady=(10, 0)
        )

        actions = ttk.Frame(self)
        actions.grid(row=3, column=0, sticky="w", pady=(0, 10))
        self.start_button = ttk.Button(actions, text="开始采集", command=self._start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(actions, text="中断采集", command=self._interrupt, state="disabled")
        self.stop_button.pack(side="left", padx=(8, 0))
        self.open_button = ttk.Button(actions, text="打开结果", command=self._open_result, state="disabled")
        self.open_button.pack(side="left", padx=8)
        ttk.Button(actions, text="关键词设置", command=self._edit_keywords).pack(side="left")
        ttk.Checkbutton(actions, text="模型精筛", variable=self.model_enabled).pack(side="left", padx=(14, 8))
        ttk.Button(actions, text="模型设置", command=self._edit_model).pack(side="left")

        log = ttk.LabelFrame(self, text="运行日志", padding=10)
        log.grid(row=4, column=0, sticky="nsew")
        log.rowconfigure(0, weight=1)
        log.columnconfigure(0, weight=1)
        self.log = tk.Text(log, height=10, width=52, state="disabled", wrap="word")
        self.log.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(log, command=self.log.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=scroll.set)
        try:
            saved_model = load_saved_model()
        except (OSError, ValueError) as error:
            self._log(f"无法读取 Windows 凭据管理器中的模型设置：{error}")
        else:
            if saved_model is not None:
                self.model_settings = saved_model
                self.remember_model_key = True

    def _choose_directory(self) -> None:
        current = Path(self.output_directory.get()).expanduser()
        selected = filedialog.askdirectory(
            parent=self.winfo_toplevel(),
            initialdir=str(current if current.is_dir() else Path.home()),
        )
        if selected:
            self.output_directory.set(selected)

    def _edit_model(self) -> None:
        window = tk.Toplevel(self)
        window.title("模型设置")
        window.transient(self.winfo_toplevel())
        panel = ttk.Frame(window, padding=16)
        panel.grid(sticky="nsew")
        window.columnconfigure(0, weight=1)
        panel.columnconfigure(1, weight=1)
        base_url = tk.StringVar(window, value=self.model_settings.base_url)
        model = tk.StringVar(window, value=self.model_settings.model_name)
        key = tk.StringVar(window, value=self.model_settings.api_key)
        remember = tk.BooleanVar(window, value=self.remember_model_key)

        for row, (label, variable, mask) in enumerate((
            ("服务地址", base_url, ""), ("模型名称", model, ""), ("API 密钥", key, "•"),
        )):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Entry(panel, textvariable=variable, show=mask, width=53).grid(
                row=row, column=1, sticky="ew", padx=(10, 0), pady=4,
            )
        ttk.Checkbutton(panel, text="将密钥保存到 Windows 凭据管理器", variable=remember).grid(
            row=3, column=1, sticky="w", pady=(6, 0),
        )
        ttk.Label(panel, text="取消勾选后，密钥仅用于当前会话。").grid(row=4, column=1, sticky="w")

        def save() -> None:
            try:
                settings = ModelSettings(base_url.get().strip(), model.get().strip(), key.get().strip())
                if remember.get():
                    if not settings.api_key:
                        raise ValueError("请输入 API 密钥，再保存到 Windows 凭据管理器。")
                    save_model_credential(settings)
                elif self.remember_model_key:
                    forget_model_credential()
            except (OSError, ValueError) as error:
                messagebox.showerror("模型设置", str(error), parent=window)
                return
            self.model_settings = settings
            self.remember_model_key = remember.get()
            window.destroy()

        buttons = ttk.Frame(panel)
        buttons.grid(row=5, column=1, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="取消", command=window.destroy).pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="保存", command=save).pack(side="left")
        window.bind("<Escape>", lambda event: window.destroy())
        window.grab_set()
        window.focus_set()

    def _load_keywords(self) -> tuple[str, ...] | None:
        try:
            return load_keywords(self.keywords_path)
        except (OSError, UnicodeError) as error:
            messagebox.showerror("关键词设置", f"无法读取关键词：{error}", parent=self)
            return None

    def _edit_keywords(self) -> None:
        keywords = self._load_keywords()
        if keywords is None:
            return

        window = tk.Toplevel(self)
        window.title("关键词设置")
        window.transient(self.winfo_toplevel())
        window.columnconfigure(0, weight=1)
        window.rowconfigure(1, weight=1)
        ttk.Label(window, text="每行一个关键词。留空时，采集不会匹配任何公告。").grid(
            row=0, column=0, columnspan=2, sticky="w", padx=12, pady=(12, 8)
        )
        editor = tk.Text(window, height=13, width=38, wrap="word", undo=True, font=("Microsoft YaHei UI", 10))
        editor.grid(row=1, column=0, sticky="nsew", padx=(12, 0))
        scroll = ttk.Scrollbar(window, command=editor.yview)
        scroll.grid(row=1, column=1, sticky="ns", padx=(0, 12))
        editor.configure(yscrollcommand=scroll.set)
        editor.insert("1.0", "\n".join(keywords))
        editor.edit_reset()

        def save() -> None:
            try:
                save_keywords(self.keywords_path, editor.get("1.0", "end-1c"))
            except (OSError, UnicodeError) as error:
                messagebox.showerror("关键词设置", f"无法保存关键词：{error}", parent=window)
                return
            window.destroy()

        buttons = ttk.Frame(window)
        buttons.grid(row=2, column=0, columnspan=2, sticky="e", padx=12, pady=12)
        ttk.Button(buttons, text="保存", command=save).pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="取消", command=window.destroy).pack(side="left")
        window.bind("<Escape>", lambda event: window.destroy())
        window.grab_set()
        editor.focus_set()

    def _start(self) -> None:
        selected_sources = {name: pages for name, (selected, pages) in self.source_options.items() if selected.get()}
        if not selected_sources:
            messagebox.showerror("采集设置", "请选择公告来源。", parent=self)
            return
        try:
            start = date.fromisoformat(self.start_date.get().strip())
            end = date.fromisoformat(self.end_date.get().strip())
        except ValueError:
            messagebox.showerror("采集设置", "请输入有效的开始和结束日期（YYYY-MM-DD）。", parent=self)
            return
        page_limits: dict[str, int] = {}
        for name, pages in selected_sources.items():
            try:
                limit = int(pages.get().strip())
                if limit < 1:
                    raise ValueError
            except ValueError:
                messagebox.showerror("采集设置", f"{name}的最多页数必须是正整数。", parent=self)
                return
            page_limits[name] = limit
        output = self.output_directory.get().strip()
        if not output:
            messagebox.showerror("采集设置", "请选择输出文件夹。", parent=self)
            return
        keywords = self._load_keywords()
        if keywords is None:
            return
        try:
            settings = CollectionSettings(
                start, end, max(page_limits.values()), Path(output).expanduser(),
                keywords=keywords,
                model=self.model_settings if self.model_enabled.get() else None,
            )
        except (ValueError, RuntimeError) as error:
            messagebox.showerror("采集设置", str(error), parent=self)
            return

        self.result = None
        stop = Event()
        self.stop = stop
        self.wait_for_browser_on_close = jingdezhen_sunshine.SOURCE in selected_sources
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.open_button.configure(state="disabled")
        self.status.set("采集中")
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        if settings.model is not None and not settings.model.api_key:
            self._log("尚未设置模型密钥，初筛命中将进入「待复核」。")
        builders = _source_builders(stop=stop, report=self.events.put)
        sources = [builders[name](start, end, limit) for name, limit in page_limits.items()]
        Thread(target=self._collect, args=(settings, sources, stop), daemon=True).start()
        self.after(100, self._poll)

    def _interrupt(self) -> None:
        if self.stop is not None:
            self.stop.set()
            self.stop_button.configure(state="disabled")
            self.status.set("中断中")
            self._log("已请求中断，正在保存已取得的结果。")

    def _collect(self, settings: CollectionSettings, sources: list[CollectionSource], stop: Event) -> None:
        try:
            self.events.put(run_collection(settings, report=self.events.put, sources=sources, stop=stop))
        except Exception as error:
            self.events.put(error)

    def close(self) -> None:
        if self.stop is None or not self.wait_for_browser_on_close:
            self.winfo_toplevel().destroy()
            return
        self.closing = True
        if not self.stop.is_set():
            self._interrupt()

    def _poll(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                if isinstance(event, str):
                    self._log(event)
                    continue
                self.stop = None
                self.stop_button.configure(state="disabled")
                self.start_button.configure(state="normal")
                if isinstance(event, CollectionResult):
                    self.result = event.workbook
                    self.status.set(event.status.value)
                    self.open_button.configure(state="normal")
                else:
                    self.status.set("失败")
                    self._log(f"采集失败：{event}")
                if self.closing:
                    self.close()
                return
        except Empty:
            self.after(100, self._poll)

    def _log(self, message: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", message + "\n")
        self.log.configure(state="disabled")
        self.log.see("end")

    def _open_result(self) -> None:
        if self.result is None:
            return
        try:
            os.startfile(self.result)
        except OSError as error:
            messagebox.showerror("打开结果", f"无法打开 {self.result}\n{error}", parent=self)


def main() -> None:
    root = tk.Tk()
    root.title("数智与设备采购公告采集")
    root.minsize(675, 420)
    window = CollectorWindow(root)
    root.protocol("WM_DELETE_WINDOW", window.close)
    root.mainloop()


if __name__ == "__main__":
    main()
