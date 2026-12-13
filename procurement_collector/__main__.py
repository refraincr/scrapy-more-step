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
from . import jiangxi_procurement, jingdezhen_sunshine
from .collection import CollectionResult, CollectionSettings, run_collection
from .credentials import forget_model_credential, load_saved_model, save_model_credential
from .exclusion import ExclusionResult, run_intelligent_exclusion, saved_exclusion_rounds, saved_initial_batches
from .keywords import KeywordSettings, load_keyword_settings, save_keyword_settings, trim_keywords
from .model import ModelSettings, send_request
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
        jiangxi_procurement.SOURCE: partial(jiangxi_procurement.source, stop=stop, report=report),
    }


SOURCE_BUILDERS = _source_builders()


class CollectorWindow(ttk.Frame):
    def __init__(self, root: tk.Tk) -> None:
        super().__init__(root, padding=18)
        self.pack(fill="both", expand=True)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(5, weight=1)
        self.events: Queue[str | CollectionResult | ExclusionResult | Exception] = Queue()
        self.result: Path | None = None
        self.exclusion_result: ExclusionResult | None = None
        self.stop: Event | None = None
        self.operation = ""
        local_app_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        self.keywords_path = local_app_data / "procurement-notice-collector" / "keywords.json"
        today = date.today()
        self.source_options = {
            name: (tk.BooleanVar(value=name == heimao.SOURCE), tk.StringVar(value="10"))
            for name in SOURCE_BUILDERS
        }
        self.start_date = tk.StringVar(value=(today - timedelta(days=29)).isoformat())
        self.end_date = tk.StringVar(value=today.isoformat())
        self.output_directory = tk.StringVar(value=str(Path.home() / "Documents" / "公告采集"))
        self.status = tk.StringVar(value="就绪")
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
        self.output_entry = ttk.Entry(settings, textvariable=self.output_directory)
        self.output_entry.grid(
            row=1, column=1, columnspan=4, sticky="ew", padx=8, pady=(10, 0)
        )
        self.output_button = ttk.Button(settings, text="选择文件夹…", command=self._choose_directory)
        self.output_button.grid(
            row=1, column=5, pady=(10, 0)
        )

        actions = ttk.Frame(self)
        actions.grid(row=3, column=0, sticky="w", pady=(0, 10))
        self.start_button = ttk.Button(actions, text="开始采集", command=self._start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(actions, text="中断采集", command=self._interrupt, state="disabled")
        self.stop_button.pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="关键词设置", command=self._edit_keywords).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="模型设置", command=self._edit_model).pack(side="left")

        results = ttk.Frame(self)
        results.grid(row=4, column=0, sticky="w", pady=(0, 10))
        self._build_result_actions(results)

        log = ttk.LabelFrame(self, text="运行日志", padding=10)
        log.grid(row=5, column=0, sticky="nsew")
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
        self.output_directory.trace_add("write", lambda *_: self._refresh_batches())
        self._refresh_batches()

    def _build_result_actions(self, parent: ttk.Frame) -> None:
        selectors = ttk.Frame(parent, style=parent.cget("style"))
        selectors.pack(fill="x", pady=(0, 6))
        selectors.columnconfigure((0, 1), weight=1)
        self.batch_selector = ttk.Combobox(selectors, width=24)
        self.round_selector = ttk.Combobox(selectors, width=31)
        for column, (label, selector) in enumerate((
            ("采集批次", self.batch_selector), ("排除轮次", self.round_selector),
        )):
            ttk.Label(selectors, text=label).grid(row=0, column=column, sticky="w")
            selector.grid(row=1, column=column, sticky="ew", padx=(0, 8) if column == 0 else 0, pady=(2, 0))
        self.batch_selector.bind("<<ComboboxSelected>>", self._select_batch)
        self.round_selector.bind("<<ComboboxSelected>>", self._select_round)

        buttons = ttk.Frame(parent, style=parent.cget("style"))
        buttons.pack(fill="x")
        self.resume_button = ttk.Button(
            buttons, text="江西站补采", command=self._resume_dialog, state="disabled",
        )
        self.resume_button.pack(side="left", padx=(0, 8))
        self.open_button = ttk.Button(buttons, text="打开初筛", command=self._open_result, state="disabled")
        self.open_button.pack(side="left")
        self.exclude_button = ttk.Button(buttons, text="智能排除", command=self._start_exclusion, state="disabled")
        self.exclude_button.pack(side="left", padx=(8, 0))
        self.open_excluded_button = ttk.Button(
            buttons, text="打开排除", command=self._open_excluded, state="disabled",
        )
        self.open_excluded_button.pack(side="left", padx=(8, 0))
        self.open_refined_button = ttk.Button(
            buttons, text="打开精筛", command=self._open_refined, state="disabled",
        )
        self.open_refined_button.pack(side="left", padx=(8, 0))

    def _refresh_batches(self, preferred_batch: str | None = None) -> None:
        self.batches: dict[str, Path] = {}
        output = self.output_directory.get().strip()
        if output:
            try:
                self.batches = saved_initial_batches(Path(output).expanduser())
            except (OSError, RuntimeError) as error:
                self._log(f"无法读取采集批次：{error}")
        self.batch_selector.configure(values=tuple(self.batches))
        batch = preferred_batch if preferred_batch in self.batches else next(iter(self.batches), "")
        self.batch_selector.set(batch)
        self._select_batch()

    def _select_batch(self, _event: tk.Event[ttk.Combobox] | None = None) -> None:
        self.result = self.batches.get(self.batch_selector.get())
        self._refresh_rounds()

    def _refresh_rounds(self, preferred_refined: Path | None = None) -> None:
        self.rounds: dict[str, ExclusionResult] = {}
        if self.result is not None:
            try:
                self.rounds = saved_exclusion_rounds(self.result)
            except OSError as error:
                self._log(f"无法读取排除轮次：{error}")
        labels = {run_id: run_id for run_id in self.rounds}
        for run_id, result in self.rounds.items():
            if result.before_resume is None:
                labels[run_id] += "（版本读取失败）"
            elif result.before_resume:
                labels[run_id] += "（补采前生成）"
        self.round_labels = {label: run_id for run_id, label in labels.items()}
        self.round_selector.configure(values=tuple(self.round_labels))
        selected = next((key for key, result in self.rounds.items() if result.refined_workbook == preferred_refined),
                        next(iter(self.rounds), ""))
        self.round_selector.set(labels.get(selected, ""))
        self._select_round()

    def _select_round(self, _event: tk.Event[ttk.Combobox] | None = None) -> None:
        self.exclusion_result = self.rounds.get(self.round_labels.get(self.round_selector.get(), ""))
        self._refresh_result_buttons()

    def _refresh_result_buttons(self) -> None:
        has_initial = self.result is not None
        idle = self.start_button.instate(["!disabled"])
        self.output_entry.configure(state="normal" if idle else "disabled")
        self.output_button.configure(state="normal" if idle else "disabled")
        self.batch_selector.configure(state="readonly" if idle and self.batches else "disabled")
        self.round_selector.configure(state="readonly" if idle and self.rounds else "disabled")
        self.resume_button.configure(state="normal" if has_initial and idle else "disabled")
        self.open_button.configure(state="normal" if has_initial else "disabled")
        self.exclude_button.configure(state="normal" if has_initial and idle else "disabled")
        round_state = "normal" if self.exclusion_result is not None else "disabled"
        self.open_excluded_button.configure(state=round_state)
        self.open_refined_button.configure(state=round_state)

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

    def _load_keywords(self) -> KeywordSettings | None:
        try:
            return load_keyword_settings(self.keywords_path)
        except (OSError, ValueError) as error:
            messagebox.showerror("关键词设置", f"无法读取关键词：{error}", parent=self)
            return None

    def _edit_keywords(self) -> None:
        keywords = self._load_keywords()
        if keywords is None:
            return

        window = tk.Toplevel(self)
        window.title("关键词设置")
        window.transient(self.winfo_toplevel())
        window.columnconfigure(0, weight=1, uniform="keywords")
        window.columnconfigure(1, weight=1, uniform="keywords")
        window.rowconfigure(2, weight=1)
        ttk.Label(window, text="每行一项。完全落在排除短语内的关键词命中无效。").grid(
            row=0, column=0, columnspan=2, sticky="w", padx=12, pady=(12, 8)
        )
        editors: list[tk.Text] = []
        for column, (label, terms) in enumerate((
            ("纳入关键词", keywords.included),
            ("排除短语", keywords.excluded_phrases),
        )):
            ttk.Label(window, text=label).grid(row=1, column=column, sticky="w", padx=12)
            area = ttk.Frame(window)
            area.grid(row=2, column=column, sticky="nsew", padx=12, pady=(4, 0))
            area.columnconfigure(0, weight=1)
            area.rowconfigure(0, weight=1)
            editor = tk.Text(area, height=13, width=28, wrap="word", undo=True, font=("Microsoft YaHei UI", 10))
            editor.grid(row=0, column=0, sticky="nsew")
            scroll = ttk.Scrollbar(area, command=editor.yview)
            scroll.grid(row=0, column=1, sticky="ns")
            editor.configure(yscrollcommand=scroll.set)
            editor.insert("1.0", "\n".join(terms))
            editor.edit_reset()
            editors.append(editor)
        included, excluded = editors

        def save() -> None:
            settings = KeywordSettings(
                trim_keywords(included.get("1.0", "end-1c").splitlines()),
                trim_keywords(excluded.get("1.0", "end-1c").splitlines()),
            )
            try:
                save_keyword_settings(self.keywords_path, settings)
            except OSError as error:
                messagebox.showerror("关键词设置", f"无法保存关键词：{error}", parent=window)
                return
            window.destroy()

        buttons = ttk.Frame(window)
        buttons.grid(row=3, column=0, columnspan=2, sticky="e", padx=12, pady=12)
        ttk.Button(buttons, text="保存", command=save).pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="取消", command=window.destroy).pack(side="left")
        window.bind("<Escape>", lambda event: window.destroy())
        window.grab_set()
        included.focus_set()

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
                keywords=keywords.included, excluded_phrases=keywords.excluded_phrases,
            )
        except (ValueError, RuntimeError) as error:
            messagebox.showerror("采集设置", str(error), parent=self)
            return

        stop = Event()
        builders = _source_builders(stop=stop, report=self.events.put)
        sources = [builders[name](start, end, limit) for name, limit in page_limits.items()]
        self._begin_collection(settings, sources, stop)

    def _resume_dialog(self) -> None:
        target = self.result
        if target is None or self.stop is not None:
            return
        try:
            start = date.fromisoformat(self.start_date.get().strip())
            end = date.fromisoformat(self.end_date.get().strip())
            if start > end:
                raise ValueError
        except ValueError:
            messagebox.showerror("补采设置", "请输入有效的发布日期范围（YYYY-MM-DD）。", parent=self)
            return
        keywords = self._load_keywords()
        if keywords is None:
            return

        window = tk.Toplevel(self)
        window.title("江西省政府采购网补采")
        window.transient(self.winfo_toplevel())
        panel = ttk.Frame(window, padding=16)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        panel.rowconfigure(2, weight=0)
        details = ttk.Frame(panel)
        details.grid(row=1, column=0, sticky="nsew")
        details.rowconfigure(0, weight=1)
        details.columnconfigure(0, weight=1)
        confirmation = tk.Text(details, width=65, height=8, wrap="word")
        confirmation.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(details, command=confirmation.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        confirmation.configure(yscrollcommand=scroll.set)
        included = "、".join(keywords.included) or "无"
        excluded = "、".join(keywords.excluded_phrases) or "无"
        confirmation.insert("1.0", (
            f"初筛工作簿：{target}\n发布日期范围：{start} 至 {end}\n"
            f"纳入关键词：{included}\n排除短语：{excluded}"
        ))
        confirmation.configure(state="disabled")
        fields = ttk.Frame(panel)
        fields.grid(row=2, column=0, sticky="w", pady=(10, 0))
        first = ttk.Spinbox(fields, from_=1, to=float("inf"), width=8)
        limit = ttk.Spinbox(fields, from_=1, to=float("inf"), width=8)
        for label, field in (("起始页", first), ("最多页数", limit)):
            ttk.Label(fields, text=label).pack(side="left", padx=(0, 6))
            field.pack(side="left", padx=(0, 12))
        first.set("1")
        limit.set(self.source_options[jiangxi_procurement.SOURCE][1].get())

        def begin() -> None:
            try:
                start_page = int(first.get())
                max_pages = int(limit.get())
                if min(start_page, max_pages) < 1:
                    raise ValueError
            except ValueError:
                messagebox.showerror("补采设置", "起始页和最多页数必须是正整数。", parent=window)
                return
            settings = CollectionSettings(
                start, end, max_pages, target.parent,
                keywords=keywords.included, excluded_phrases=keywords.excluded_phrases,
            )
            stop = Event()
            source = jiangxi_procurement.source(start, end, max_pages, start_page=start_page, stop=stop, report=self.events.put)
            window.destroy()
            self._begin_collection(settings, [source], stop, target)

        actions = ttk.Frame(panel)
        actions.grid(row=3, column=0, sticky="e", pady=(10, 0))
        ttk.Button(actions, text="开始补采", command=begin).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="取消", command=window.destroy).pack(side="left")
        window.bind("<Escape>", lambda _event: window.destroy())
        window.wait_visibility()
        window.grab_set()
        first.focus_set()

    def _begin_collection(
        self, settings: CollectionSettings, sources: list[CollectionSource], stop: Event,
        target: Path | None = None,
    ) -> None:
        self.stop = stop
        self.operation = "采集" if target is None else "补采"
        self.start_button.configure(state="disabled")
        self.stop_button.configure(text=f"中断{self.operation}", state="normal")
        self._refresh_result_buttons()
        self.status.set(f"{self.operation}中")
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        Thread(target=self._collect, args=(settings, sources, stop, target), daemon=True).start()
        self.after(100, self._poll)

    def _interrupt(self) -> None:
        if self.stop is not None:
            self.stop.set()
            self.stop_button.configure(state="disabled")
            self.status.set("中断中")
            self._log("已请求中断，正在保存已取得的结果。")

    def _collect(
        self, settings: CollectionSettings, sources: list[CollectionSource], stop: Event,
        target: Path | None = None,
    ) -> None:
        try:
            self.events.put(run_collection(settings, report=self.events.put, sources=sources, stop=stop,
                                           initial_only=True, initial_workbook=target))
        except Exception as error:
            self.events.put(error)

    def _start_exclusion(self) -> None:
        if self.result is None or self.start_button.instate(["disabled"]):
            return
        stop = Event()
        self.stop = stop
        self.operation = "智能排除"
        self.start_button.configure(state="disabled")
        self.stop_button.configure(text="中断智能排除", state="normal")
        self._refresh_result_buttons()
        self.status.set("智能排除中")
        self._log(f"开始智能排除 · {self.result.name}")
        Thread(target=self._exclude, args=(self.result, self.model_settings, stop), daemon=True).start()
        self.after(100, self._poll)

    def _exclude(self, initial_workbook: Path, settings: ModelSettings, stop: Event) -> None:
        try:
            self.events.put(run_intelligent_exclusion(
                initial_workbook, settings, report=self.events.put, send_model_request=send_request, stop=stop,
            ))
        except Exception as error:
            self.events.put(error)

    def _poll(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                if isinstance(event, str):
                    self._log(event)
                    continue
                stop_requested = self.stop is not None and self.stop.is_set()
                self.stop = None
                self.stop_button.configure(text="中断采集", state="disabled")
                self.start_button.configure(state="normal")
                if isinstance(event, CollectionResult):
                    self._refresh_batches(event.batch_id)
                    self.status.set(event.status.value)
                elif isinstance(event, ExclusionResult):
                    self._refresh_rounds(event.refined_workbook)
                    self.status.set("智能排除已中断" if stop_requested or event.interrupted else "智能排除完成")
                else:
                    self.status.set("失败")
                    self._log(f"{self.operation}失败：{event}")
                self._refresh_result_buttons()
                return
        except Empty:
            self.after(100, self._poll)

    def _log(self, message: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", message + "\n")
        self.log.configure(state="disabled")
        self.log.see("end")

    def _open_result(self) -> None:
        if self.result is not None:
            self._open_workbook(self.result, "打开初筛")

    def _open_excluded(self) -> None:
        if self.exclusion_result is not None:
            self._open_workbook(self.exclusion_result.excluded_workbook, "打开排除")

    def _open_refined(self) -> None:
        if self.exclusion_result is not None:
            self._open_workbook(self.exclusion_result.refined_workbook, "打开精筛")

    def _open_workbook(self, workbook: Path, title: str) -> None:
        try:
            os.startfile(workbook)
        except OSError as error:
            messagebox.showerror(title, f"无法打开 {workbook}\n{error}", parent=self)


def main() -> None:
    root = tk.Tk()
    root.title("数智与设备采购公告采集")
    root.minsize(675, 420)
    CollectorWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
