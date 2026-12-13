"""Start the Windows desktop interface."""

from __future__ import annotations

import os
import tkinter as tk
from collections import Counter
from collections.abc import Callable
from datetime import date, timedelta
from functools import partial
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from tkinter import filedialog, messagebox, ttk

from . import ccgp, heimao, intermediary, jiangxi_bidding, jiangxi_emall, xindian
from . import jiangxi_procurement, jingdezhen_sunshine
from .collection import CollectionResult, CollectionSettings, CollectionStatus, run_collection
from .credentials import forget_model_credential, load_saved_model, save_model_credential
from .exclusion import ExclusionResult, run_intelligent_exclusion, saved_exclusion_rounds, saved_initial_batches
from .keywords import KeywordSettings, load_keyword_settings, save_keyword_settings, trim_keywords
from .log_messages import LogLevel, LogMessage, SourceProgressMessage
from .model import ModelSettings, send_request
from .sources import CollectionSource
from .ui_theme import ACCENT, BACKGROUND, CONTROL_BORDER, FONT, INK, INSET, STATUS_COLORS, SURFACE, configure_theme


def _heimao_source(_start: date, _end: date, max_pages: int) -> CollectionSource:
    return CollectionSource(heimao.SOURCE, lambda: heimao.read_notices(heimao.fetch_html, max_pages))


def _source_builders(
    *, stop: Event | None = None, report: Callable[[str], None] = print,
) -> dict[str, Callable[[date, date, int], CollectionSource]]:
    return {
        heimao.SOURCE: _heimao_source,
        xindian.SOURCE: lambda start, _end, max_pages: xindian.source(start, max_pages),
        intermediary.SOURCE: partial(intermediary.source, stop=stop),
        jiangxi_bidding.SOURCE: jiangxi_bidding.source,
        jiangxi_emall.SOURCE: jiangxi_emall.source,
        ccgp.SOURCE: ccgp.source,
        jingdezhen_sunshine.SOURCE: partial(jingdezhen_sunshine.source, stop=stop, report=report),
        jiangxi_procurement.SOURCE: partial(jiangxi_procurement.source, stop=stop),
    }


SOURCE_BUILDERS = _source_builders()
RETRY_SOURCES = frozenset({intermediary.SOURCE, jiangxi_bidding.SOURCE, jiangxi_emall.SOURCE})


def _run_label(run_id: str, *, precise: bool = False) -> str:
    day, time, suffix = run_id.split("-")
    clock = f"{time[:2]}:{time[2:4]}:{time[4:6]}"
    if precise:
        clock += time[6:]
    return f"{day[:4]}-{day[4:6]}-{day[6:]} {clock} · {suffix if precise else suffix[:6]}"


def _run_labels(ids: tuple[str, ...]) -> dict[str, str]:
    labels = {run_id: _run_label(run_id) for run_id in ids}
    counts = Counter(labels.values())
    return {run_id: _run_label(run_id, precise=True) if counts[label] > 1 else label
            for run_id, label in labels.items()}


class CollectorWindow(ttk.Frame):
    def __init__(self, root: tk.Tk) -> None:
        configure_theme(root)
        super().__init__(root, style="App.TFrame", padding=(20, 14))
        self.pack(fill="both", expand=True)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self.events: Queue[str | CollectionResult | ExclusionResult | Exception] = Queue()
        self.result: Path | None = None
        self.exclusion_result: ExclusionResult | None = None
        self.stop: Event | None = None
        self.operation = ""
        self.task_result: CollectionResult | ExclusionResult | None = None
        self.task_batch = ""
        self.task_summary = tk.StringVar()
        self.current_source = tk.StringVar()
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

        header = ttk.Frame(self, style="App.TFrame")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="数智与设备采购公告采集", style="AppTitle.TLabel").grid(row=0, column=0, sticky="w")
        self.status_badge = ttk.Label(header, textvariable=self.status, style="Ready.TLabel")
        self.status_badge.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self.viewport = ttk.Frame(self, style="App.TFrame")
        self.viewport.grid(row=1, column=0, sticky="nsew")
        self.viewport.rowconfigure(0, weight=1)
        self.viewport.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(self.viewport, background=BACKGROUND, highlightthickness=0, yscrollincrement=16)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.workspace_scroll = ttk.Scrollbar(self.viewport, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.workspace_scroll.set)

        self.workspace = ttk.Frame(self.canvas, style="App.TFrame")
        self.workspace_window = self.canvas.create_window(0, 0, anchor="nw", window=self.workspace)
        self.configuration = ttk.Frame(self.workspace, style="App.TFrame")
        self._build_sources(self.configuration)
        self._build_settings(self.configuration)
        self.log_panel = self._build_log(self.workspace)
        self.wide_layout: bool | None = None
        self.viewport.bind("<Configure>", self._layout_workspace)
        self.canvas.bind("<Configure>", self._size_workspace)
        self.workspace.bind("<Configure>", self._size_workspace)
        root.bind("<MouseWheel>", self._scroll_workspace, add="+")
        root.bind("<FocusIn>", self._reveal_focus, add="+")
        self._build_actions()
        try:
            saved_model = load_saved_model()
        except (OSError, ValueError) as error:
            self._log(LogMessage(f"无法读取 Windows 凭据管理器中的模型设置：{error}", LogLevel.WARNING))
        else:
            if saved_model is not None:
                self.model_settings = saved_model
                self.remember_model_key = True
        self.output_directory.trace_add("write", lambda *_: self._refresh_batches())
        self._refresh_batches()

    def _build_sources(self, parent: ttk.Frame) -> None:
        panel = ttk.Frame(parent, style="Panel.TFrame", padding=(14, 10))
        panel.pack(fill="x", pady=(0, 10))
        panel.columnconfigure(0, weight=1)
        ttk.Label(panel, text="公告来源", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        count = ttk.Label(panel, style="Hint.TLabel")
        count.grid(row=2, column=0, sticky="w")
        ttk.Separator(panel).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 4))
        ttk.Label(panel, text="最多页数", style="Hint.TLabel").grid(row=2, column=1, sticky="e")

        def update_count(*_args: str) -> None:
            selected_count = sum(selected.get() for selected, _ in self.source_options.values())
            count.configure(text=f"已选 {selected_count} / {len(self.source_options)}")

        update_count()
        for row, (name, (selected, max_pages)) in enumerate(self.source_options.items(), start=3):
            ttk.Checkbutton(panel, text=name, variable=selected).grid(row=row, column=0, sticky="w")
            page_input = ttk.Spinbox(panel, from_=1, to=float("inf"), textvariable=max_pages,
                                    width=6, justify="right")
            page_input.grid(row=row, column=1, sticky="e", pady=1)
            page_input.bind("<MouseWheel>", self._scroll_page_input)
            selected.trace_add("write", update_count)

    def _build_settings(self, parent: ttk.Frame) -> None:
        panel = ttk.Frame(parent, style="Panel.TFrame", padding=(14, 10))
        panel.pack(fill="x")
        panel.columnconfigure(0, weight=1)
        ttk.Label(panel, text="采集设置", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(panel, text="发布日期范围", style="Hint.TLabel").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Label(panel, text="YYYY-MM-DD", style="Hint.TLabel").grid(row=1, column=1, sticky="e", pady=(6, 0))
        dates = ttk.Frame(panel)
        dates.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(3, 0))
        dates.columnconfigure((0, 2), weight=1, uniform="date_fields")
        ttk.Entry(dates, textvariable=self.start_date, width=12).grid(row=0, column=0, sticky="ew")
        ttk.Label(dates, text="至").grid(row=0, column=1, padx=8)
        ttk.Entry(dates, textvariable=self.end_date, width=12).grid(row=0, column=2, sticky="ew")
        ttk.Label(panel, text="输出文件夹", style="Hint.TLabel").grid(row=3, column=0, sticky="w", pady=(6, 0))
        self.output_entry = ttk.Entry(panel, textvariable=self.output_directory, width=22)
        self.output_entry.grid(
            row=4, column=0, sticky="ew", pady=(3, 0), padx=(0, 8)
        )
        self.output_button = ttk.Button(panel, text="浏览…", width=7, command=self._choose_directory)
        self.output_button.grid(row=4, column=1, pady=(3, 0))
        ttk.Separator(panel).grid(row=5, column=0, columnspan=2, sticky="ew", pady=8)
        filters = ttk.Frame(panel)
        filters.grid(row=6, column=0, columnspan=2, sticky="ew")
        filters.columnconfigure((0, 1), weight=1, uniform="settings_actions")
        ttk.Button(filters, text="模型设置", command=self._edit_model).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ttk.Button(filters, text="关键词设置", command=self._edit_keywords).grid(row=0, column=1, sticky="ew", padx=(4, 0))

    def _build_log(self, parent: ttk.Frame) -> ttk.Frame:
        panel = ttk.Frame(parent, style="Panel.TFrame", padding=(14, 10))
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        ttk.Label(panel, text="运行日志", style="Section.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 10))
        ttk.Label(panel, textvariable=self.current_source, style="Hint.TLabel").grid(
            row=0, column=1, sticky="e", padx=(8, 0), pady=(0, 10)
        )
        log_area = ttk.Frame(panel)
        log_area.grid(row=1, column=0, columnspan=2, sticky="nsew")
        log_area.rowconfigure(0, weight=1)
        log_area.columnconfigure(0, weight=1)
        self.log = self._text_area(log_area, width=27, height=9)
        self.log.tag_configure(LogLevel.ERROR, foreground=STATUS_COLORS["Error"][1])
        self.log.tag_configure(LogLevel.WARNING, foreground=STATUS_COLORS["Warning"][1])
        self.log.configure(state="disabled", takefocus=False)
        self.log_empty = ttk.Label(log_area, text="开始采集后将在这里显示运行进度。", style="InsetHint.TLabel")
        self.log_empty.place(x=11, y=10)
        return panel

    def _build_actions(self) -> None:
        results = ttk.Frame(self, style="Panel.TFrame", padding=(12, 8))
        results.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        self._build_result_actions(results)

    def _build_result_actions(self, parent: ttk.Frame) -> None:
        summary = ttk.Label(parent, textvariable=self.task_summary, style="Hint.TLabel", justify="left")
        parent.bind("<Configure>", lambda event: summary.configure(wraplength=max(1, event.width - 26)))

        selectors = ttk.Frame(parent)
        selectors.pack(fill="x", pady=(0, 8))
        selectors.columnconfigure((0, 1), weight=1, uniform="history")
        self.batch_selector = ttk.Combobox(selectors, width=1)
        self.round_selector = ttk.Combobox(selectors, width=1)
        for column, (label, selector) in enumerate((
            ("所选采集批次", self.batch_selector), ("所选排除轮次", self.round_selector),
        )):
            ttk.Label(selectors, text=label, style="Hint.TLabel").grid(row=0, column=column, sticky="w")
            selector.grid(row=1, column=column, sticky="ew", padx=(0, 8) if column == 0 else 0, pady=(2, 0))
        self.batch_selector.bind("<<ComboboxSelected>>", self._select_batch)
        self.round_selector.bind("<<ComboboxSelected>>", self._select_round)

        self.buttons = ttk.Frame(parent)
        self.buttons.pack(fill="x")
        self.buttons.bind("<Configure>", lambda _event: self._layout_actions())
        self.start_button = ttk.Button(self.buttons, text="开始采集", command=self._start, style="Footer.TButton")
        self.stop_button = ttk.Button(self.buttons, text="中断采集", command=self._interrupt, state="disabled",
                                      style="Footer.TButton")
        self.open_button = ttk.Button(
            self.buttons, text="打开初筛结果", command=self._open_result, state="disabled", style="Footer.TButton",
        )
        self.resume_button = ttk.Button(
            self.buttons, text="江西站补采", command=self._resume_dialog, state="disabled", style="Footer.TButton",
        )
        self.exclude_button = ttk.Button(
            self.buttons, text="智能排除", command=self._start_exclusion, state="disabled", style="Footer.TButton",
        )
        self.open_excluded_button = ttk.Button(
            self.buttons, text="打开排除结果", command=self._open_excluded, state="disabled", style="Footer.TButton",
        )
        self.open_refined_button = ttk.Button(
            self.buttons, text="打开精筛结果", command=self._open_refined, state="disabled", style="Footer.TButton",
        )
        self.action_buttons = (self.start_button, self.stop_button, self.resume_button, self.open_button, self.exclude_button,
                               self.open_excluded_button, self.open_refined_button)
        self.primary_action = self.start_button

        def show_summary(*_args: str) -> None:
            if self.task_summary.get():
                summary.pack(fill="x", pady=(0, 5), before=selectors)
            else:
                summary.pack_forget()

        self.task_summary.trace_add("write", show_summary)

    def _layout_actions(self) -> None:
        hidden = self.start_button if self.stop is not None else self.stop_button
        focused = self.focus_get()
        move_focus = isinstance(focused, ttk.Button) and focused in self.action_buttons and (
            focused is hidden or focused.instate(["disabled"])
        )
        hidden.place_forget()
        x, y = 0, 0
        available = self.buttons.winfo_width()
        visible = (self.primary_action, *(button for button in self.action_buttons
                                         if button not in (self.primary_action, hidden)))
        height = max(button.winfo_reqheight() for button in visible)
        for button in visible:
            width = button.winfo_reqwidth()
            if x and x + width > available:
                x, y = 0, y + height + 5
            button.place(x=x, y=y, height=height)
            button.lift()
            x += width + 6
        self.buttons.configure(height=y + height)
        if move_focus and self.primary_action.instate(["!disabled"]):
            self.primary_action.focus_set()

    def _refresh_batches(self, preferred_batch: str | None = None) -> None:
        self.batches: dict[str, Path] = {}
        output = self.output_directory.get().strip()
        if output:
            try:
                self.batches = saved_initial_batches(Path(output).expanduser())
            except (OSError, RuntimeError) as error:
                self._log(f"无法读取采集批次：{error}")
        labels = _run_labels(tuple(self.batches))
        self.batch_labels = {label: run_id for run_id, label in labels.items()}
        self.batch_selector.configure(values=tuple(self.batch_labels))
        batch = preferred_batch if preferred_batch in self.batches else next(iter(self.batches), "")
        self.batch_selector.set(labels.get(batch, "当前目录尚无采集批次"))
        self._select_batch()

    def _select_batch(self, _event: tk.Event[ttk.Combobox] | None = None) -> None:
        self.result = self.batches.get(self.batch_labels.get(self.batch_selector.get(), ""))
        self._refresh_rounds()

    def _refresh_rounds(self, preferred_refined: Path | None = None) -> None:
        self.rounds: dict[str, ExclusionResult] = {}
        if self.result is not None:
            try:
                self.rounds = saved_exclusion_rounds(self.result)
            except OSError as error:
                self._log(f"无法读取排除轮次：{error}")
        labels = _run_labels(tuple(self.rounds))
        for run_id, result in self.rounds.items():
            if result.before_resume is None:
                labels[run_id] += "（版本读取失败）"
            elif result.before_resume:
                labels[run_id] += "（补采前生成）"
        self.round_labels = {label: run_id for run_id, label in labels.items()}
        self.round_selector.configure(values=tuple(self.round_labels))
        selected = next((key for key, result in self.rounds.items() if result.refined_workbook == preferred_refined),
                        next(iter(self.rounds), ""))
        self.round_selector.set(labels.get(selected, "所选批次尚无排除轮次" if self.result else "暂无排除轮次"))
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
        self.open_button.configure(state="normal" if has_initial else "disabled")
        self.resume_button.configure(state="normal" if has_initial and idle else "disabled")
        self.exclude_button.configure(state="normal" if has_initial and idle else "disabled")
        round_state = "normal" if self.exclusion_result is not None else "disabled"
        self.open_excluded_button.configure(state=round_state)
        self.open_refined_button.configure(state=round_state)
        current = self.task_result
        current_initial = current if isinstance(current, CollectionResult) and current.workbook == self.result else None
        current_round = (isinstance(current, ExclusionResult) and self.exclusion_result is not None
                         and current.refined_workbook == self.exclusion_result.refined_workbook)
        self.open_button.configure(
            text="打开已保存的初筛" if current_initial and not current_initial.complete else "打开初筛结果",
        )
        if not idle:
            primary = self.stop_button
        elif current_initial:
            primary = self.open_button
        elif current_round:
            primary = self.open_refined_button
        else:
            primary = self.start_button
        self.primary_action = primary
        for button in self.action_buttons:
            button.configure(style="Primary.TButton" if button is primary else "Footer.TButton")
        self.after_idle(self._layout_actions)
        if not self.operation:
            guidance = "运行智能排除前，可在「模型设置」填写 API 密钥。"
            self.task_summary.set(guidance if has_initial and not self.model_settings.api_key else "")

    def _layout_workspace(self, _event: tk.Event[ttk.Frame] | None = None, *, reset: bool = False) -> None:
        configuration_width = self.configuration.winfo_reqwidth()
        gap = 12
        form_width = max(configuration_width, round(3.7 * self.winfo_fpixels("1i")))
        log_width = round(3.4 * self.winfo_fpixels("1i"))
        wide = self.viewport.winfo_width() >= form_width + log_width + gap
        if wide == self.wide_layout and not reset:
            return
        self.wide_layout = wide
        log_first = not wide and self.stop is not None
        self.workspace.columnconfigure(0, weight=int(not wide), minsize=form_width if wide else 0)
        self.workspace.columnconfigure(1, weight=int(wide))
        self.workspace.rowconfigure(0, weight=int(wide))
        self.workspace.rowconfigure(1, weight=0)
        self.configuration.grid(row=int(log_first), column=0, sticky="nsew",
                                padx=(0, gap) if wide else 0, pady=(10, 0) if log_first else 0)
        self.log_panel.grid(row=0 if wide or log_first else 1, column=int(wide), sticky="nsew",
                            pady=0 if wide or log_first else (10, 0))
        (self.configuration if log_first else self.log_panel).lift()
        self.log_panel.grid_propagate(not log_first)
        self.canvas.yview_moveto(0)
        self.after_idle(self._size_workspace)

    def _size_workspace(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        width, visible_height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if not self.wide_layout and self.stop is not None:
            log_height = max(105, visible_height)
            self.log_panel.configure(height=log_height)
            height = log_height + 10 + self.configuration.winfo_reqheight()
        else:
            height = max(visible_height, self.workspace.winfo_reqheight())
        self.canvas.itemconfigure(self.workspace_window, width=width, height=height)
        self.canvas.configure(scrollregion=(0, 0, width, height))
        if height > visible_height:
            self.workspace_scroll.grid(row=0, column=1, sticky="ns", padx=(6, 0))
        else:
            self.workspace_scroll.grid_remove()

    def _scroll_workspace(self, event: tk.Event[tk.Misc]) -> None:
        widget = event.widget
        in_workspace = widget is self.canvas or str(widget).startswith(f"{self.workspace}.")
        handles_wheel = isinstance(widget, tk.Text) or (isinstance(widget, ttk.Spinbox) and self.focus_get() is widget)
        if self.workspace_scroll.winfo_ismapped() and in_workspace and not handles_wheel:
            self.canvas.yview_scroll(-int(event.delta / 120) * 3, "units")

    def _scroll_page_input(self, event: tk.Event[ttk.Spinbox]) -> str | None:
        if self.focus_get() is event.widget:
            return None
        self._scroll_workspace(event)
        return "break"

    def _reveal_focus(self, event: tk.Event[tk.Misc]) -> None:
        widget = event.widget
        if self.workspace_scroll.winfo_ismapped() and str(widget).startswith(f"{self.workspace}."):
            top = self.canvas.canvasy(0)
            bottom = top + self.canvas.winfo_height()
            widget_top = widget.winfo_rooty() - self.workspace.winfo_rooty()
            widget_bottom = widget_top + widget.winfo_height()
            if widget_top < top or widget.winfo_height() > self.canvas.winfo_height():
                self.canvas.yview_moveto(max(0, widget_top - 16) / self.workspace.winfo_height())
            elif widget_bottom > bottom:
                offset = widget_bottom - self.canvas.winfo_height() + 16
                self.canvas.yview_moveto(offset / self.workspace.winfo_height())

    def _choose_directory(self) -> None:
        current = Path(self.output_directory.get()).expanduser()
        selected = filedialog.askdirectory(
            parent=self.winfo_toplevel(),
            title="选择输出文件夹",
            initialdir=str(current if current.is_dir() else Path.home()),
        )
        if selected:
            self.output_directory.set(selected)

    def _edit_model(self) -> None:
        window, content = self._settings_dialog("模型设置")
        panel = ttk.Frame(content, style="Panel.TFrame", padding=(16, 13))
        panel.grid(row=2, column=0, sticky="ew")
        panel.columnconfigure(1, weight=1)
        base_url = tk.StringVar(window, value=self.model_settings.base_url)
        model = tk.StringVar(window, value=self.model_settings.model_name)
        key = tk.StringVar(window, value=self.model_settings.api_key)
        remember = tk.BooleanVar(window, value=self.remember_model_key)

        entries: list[ttk.Entry] = []
        for row, (label, variable, mask) in enumerate((
            ("服务地址", base_url, ""), ("模型名称", model, ""), ("API 密钥", key, "•"),
        )):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w", pady=4)
            entry = ttk.Entry(panel, textvariable=variable, show=mask, width=47)
            entry.grid(row=row, column=1, sticky="ew", padx=(12, 0), pady=4)
            entries.append(entry)
        ttk.Checkbutton(panel, text="将密钥保存到 Windows 凭据管理器", variable=remember).grid(
            row=3, column=1, sticky="w", padx=(12, 0), pady=(6, 0),
        )
        ttk.Label(panel, text="未勾选时，密钥仅用于当前会话。", style="Hint.TLabel").grid(
            row=4, column=1, sticky="w", padx=(12, 0), pady=(3, 2)
        )
        show_error = self._dialog_feedback(content, window)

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
                show_error(str(error))
                return
            self.model_settings = settings
            self.remember_model_key = remember.get()
            window.destroy()
            self._refresh_result_buttons()

        for entry in entries:
            entry.bind("<Return>", lambda _event: save())
        self._dialog_actions(content, window, save)
        self._show_dialog(window, entries[0], resizable_height=False)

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

        window, content = self._settings_dialog("关键词设置")
        ttk.Label(content, text="每行输入一项，可直接粘贴多行。", style="DialogHint.TLabel").grid(
            row=1, column=0, sticky="w", pady=(0, 10)
        )
        editors = ttk.Frame(content, style="App.TFrame")
        editors.grid(row=2, column=0, sticky="nsew")
        editors.columnconfigure((0, 1), weight=1, uniform="keyword_editors")
        editors.rowconfigure(0, weight=1)
        included_panel, included = self._keyword_editor(
            editors, "纳入关键词", "留空时不会匹配公告。", keywords.included
        )
        excluded_panel, excluded = self._keyword_editor(
            editors, "排除短语", "关键词命中完全落在短语内时失效。", keywords.excluded_phrases
        )
        included_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        excluded_panel.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        two_columns = True
        pixels_per_inch = window.winfo_fpixels("1i")

        def reflow(event: tk.Event[ttk.Frame]) -> None:
            nonlocal two_columns
            wide = event.width >= round(5.5 * pixels_per_inch)
            if wide == two_columns:
                return
            two_columns = wide
            uniform = "keyword_editors" if wide else ""
            editors.columnconfigure(0, weight=1, uniform=uniform)
            editors.columnconfigure(1, weight=int(wide), uniform=uniform)
            editors.rowconfigure((0, 1), uniform="" if wide else "keyword_editors")
            editors.rowconfigure(1, weight=int(not wide))
            included_panel.grid_configure(padx=(0, 6) if wide else 0)
            excluded_panel.grid_configure(row=0 if wide else 1, column=int(wide),
                                          padx=(6, 0) if wide else 0, pady=0 if wide else (8, 0))

        editors.bind("<Configure>", reflow)
        show_error = self._dialog_feedback(content, window)

        def save() -> None:
            settings = KeywordSettings(
                trim_keywords(included.get("1.0", "end-1c").splitlines()),
                trim_keywords(excluded.get("1.0", "end-1c").splitlines()),
            )
            try:
                save_keyword_settings(self.keywords_path, settings)
            except (OSError, UnicodeError) as error:
                show_error(f"无法保存关键词：{error}")
                return
            window.destroy()

        self._dialog_actions(content, window, save)
        minimum_size = (round(3.9 * pixels_per_inch), round(5.25 * pixels_per_inch))
        self._show_dialog(window, included, minimum_size=minimum_size)

    def _settings_dialog(self, title: str) -> tuple[tk.Toplevel, ttk.Frame]:
        window = tk.Toplevel(self, background=BACKGROUND)
        window.withdraw()
        window.title(title)
        window.transient(self.winfo_toplevel())
        panel = ttk.Frame(window, style="App.TFrame", padding=(20, 16))
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(2, weight=1)
        ttk.Label(panel, text=title, style="DialogTitle.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 10))
        return window, panel

    @staticmethod
    def _dialog_feedback(panel: ttk.Frame, window: tk.Toplevel) -> Callable[[str], None]:
        label = ttk.Label(panel, style="DialogError.TLabel", justify="left")
        minimum: tuple[int, int] | None = None
        feedback_height = 0

        def reflow(_event: tk.Event[ttk.Frame] | None = None) -> None:
            nonlocal feedback_height
            if minimum is None:
                return
            label.configure(wraplength=max(1, panel.winfo_width() - 56))
            new_height = label.winfo_reqheight() + 8
            extra_height = new_height - feedback_height
            if not extra_height:
                return
            feedback_height = new_height
            width, height = window.winfo_width(), window.winfo_height()
            window.minsize(minimum[0], minimum[1] + feedback_height)
            if extra_height > 0:
                window.geometry(f"{width}x{height + extra_height}")

        def show(message: str) -> None:
            nonlocal minimum
            if minimum is None:
                minimum = window.minsize()
            label.configure(text=message)
            label.grid(row=3, column=0, sticky="ew", pady=(8, 0))
            reflow()

        panel.bind("<Configure>", reflow, add="+")
        return show

    @staticmethod
    def _dialog_actions(
        panel: ttk.Frame, window: tk.Toplevel, save: Callable[[], None], *, label: str = "保存",
    ) -> None:
        buttons = ttk.Frame(panel, style="App.TFrame")
        buttons.grid(row=4, column=0, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="取消", command=window.destroy, style="Footer.TButton").pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(buttons, text=label, command=save, style="Primary.TButton").pack(side="left")

    def _show_dialog(
        self, window: tk.Toplevel, focus: tk.Misc, *,
        resizable_height: bool = True, minimum_size: tuple[int, int] | None = None,
    ) -> None:
        window.update_idletasks()
        owner = self.winfo_toplevel()
        width, height = window.winfo_reqwidth(), window.winfo_reqheight()
        min_width, min_height = minimum_size or (width, height)
        width, height = max(width, min_width), max(height, min_height)
        center_x = owner.winfo_rootx() + owner.winfo_width() // 2
        center_y = owner.winfo_rooty() + owner.winfo_height() // 2
        left, top = center_x - width // 2, center_y - height // 2
        screen_width, screen_height = owner.winfo_screenwidth(), owner.winfo_screenheight()
        if 0 <= center_x < screen_width and 0 <= center_y < screen_height:
            left = min(max(left, 0), max(0, screen_width - width))
            top = min(max(top, 32), max(32, screen_height - height))
        window.geometry(f"{width}x{height}+{left}+{top}")
        window.minsize(min_width, min_height)
        window.resizable(True, resizable_height)
        window.bind("<Escape>", lambda _event: window.destroy())
        window.deiconify()
        window.wait_visibility()
        window.grab_set()
        focus.focus_set()

    @staticmethod
    def _text_area(parent: ttk.Frame, *, width: int, height: int, undo: bool = False) -> tk.Text:
        editor = tk.Text(parent, height=height, width=width, wrap="word", undo=undo, font=(FONT, 10),
                         background=INSET, foreground=INK, insertbackground=INK,
                         selectbackground=ACCENT, selectforeground=SURFACE, borderwidth=0,
                         highlightthickness=1, highlightbackground=CONTROL_BORDER, highlightcolor=ACCENT,
                         padx=10, pady=9, spacing1=2)
        editor.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(parent, command=editor.yview)

        def update_scroll(first: str | float, last: str | float) -> None:
            start, end = float(first), float(last)
            scroll.set(start, end)
            if start > 0 or end < 1:
                scroll.grid(row=0, column=1, sticky="ns")
            else:
                scroll.grid_remove()

        editor.configure(yscrollcommand=update_scroll)
        editor.bind("<Tab>", lambda _event: CollectorWindow._focus_text_neighbor(editor, reverse=False))
        editor.bind("<Shift-Tab>", lambda _event: CollectorWindow._focus_text_neighbor(editor, reverse=True))
        return editor

    def _keyword_editor(
        self, parent: ttk.Frame, title: str, description: str, values: tuple[str, ...]
    ) -> tuple[ttk.Frame, tk.Text]:
        panel = ttk.Frame(parent, style="Panel.TFrame", padding=12)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(2, weight=1)
        ttk.Label(panel, text=title, style="Section.TLabel").grid(row=0, column=0, sticky="w")
        count = ttk.Label(panel, text=f"{len(values)} 项", style="Hint.TLabel")
        count.grid(row=0, column=1, sticky="e")
        hint = ttk.Label(panel, text=description, style="Hint.TLabel", justify="left",
                         wraplength=round(2.6 * panel.winfo_fpixels("1i")))
        hint.grid(
            row=1, column=0, columnspan=2, sticky="nw", pady=(5, 7)
        )
        panel.bind("<Configure>", lambda event: hint.configure(wraplength=max(1, event.width - 26)))
        area = ttk.Frame(panel)
        area.grid(row=2, column=0, columnspan=2, sticky="nsew")
        area.rowconfigure(0, weight=1)
        area.columnconfigure(0, weight=1)
        editor = self._text_area(area, width=31, height=10, undo=True)
        editor.insert("1.0", "\n".join(values))
        editor.edit_reset()
        editor.edit_modified(False)

        def update_count(_event: tk.Event[tk.Text]) -> None:
            if editor.edit_modified():
                words = trim_keywords(editor.get("1.0", "end-1c").splitlines())
                count.configure(text=f"{len(words)} 项")
                editor.edit_modified(False)

        editor.bind("<<Modified>>", update_count)
        return panel, editor

    @staticmethod
    def _focus_text_neighbor(editor: tk.Text, *, reverse: bool) -> str:
        neighbor = editor.tk_focusPrev() if reverse else editor.tk_focusNext()
        if neighbor is not None:
            neighbor.focus_set()
        return "break"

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

        window, panel = self._settings_dialog("江西省政府采购网补采")
        panel.rowconfigure(1, weight=1)
        panel.rowconfigure(2, weight=0)
        details = ttk.Frame(panel)
        details.grid(row=1, column=0, sticky="nsew")
        details.rowconfigure(0, weight=1)
        details.columnconfigure(0, weight=1)
        confirmation = self._text_area(details, width=65, height=8)
        included = "、".join(keywords.included) or "无"
        excluded = "、".join(keywords.excluded_phrases) or "无"
        confirmation.insert("1.0", (
            f"初筛工作簿：{target}\n发布日期范围：{start} 至 {end}\n"
            f"纳入关键词：{included}\n排除短语：{excluded}"
        ))
        confirmation.configure(state="disabled")
        fields = ttk.Frame(panel, style="App.TFrame")
        fields.grid(row=2, column=0, sticky="w", pady=(10, 0))
        first = ttk.Spinbox(fields, from_=1, to=float("inf"), width=8)
        limit = ttk.Spinbox(fields, from_=1, to=float("inf"), width=8)
        for label, field in (("起始页", first), ("最多页数", limit)):
            ttk.Label(fields, text=label).pack(side="left", padx=(0, 6))
            field.pack(side="left", padx=(0, 12))
        first.set("1")
        limit.set(self.source_options[jiangxi_procurement.SOURCE][1].get())
        show_error = self._dialog_feedback(panel, window)

        def begin() -> None:
            try:
                start_page = int(first.get())
                max_pages = int(limit.get())
                if min(start_page, max_pages) < 1:
                    raise ValueError
            except ValueError:
                show_error("起始页和最多页数必须是正整数。")
                return
            settings = CollectionSettings(
                start, end, max_pages, target.parent,
                keywords=keywords.included, excluded_phrases=keywords.excluded_phrases,
            )
            stop = Event()
            source = jiangxi_procurement.source(start, end, max_pages, start_page=start_page, stop=stop)
            window.destroy()
            self._begin_collection(settings, [source], stop, target)

        self._dialog_actions(panel, window, begin, label="开始补采")
        self._show_dialog(window, first)

    def _begin_collection(
        self, settings: CollectionSettings, sources: list[CollectionSource], stop: Event,
        target: Path | None = None,
    ) -> None:
        self.stop = stop
        self.operation = "采集" if target is None else "补采"
        self.task_result = None
        self.task_batch = ""
        self.task_summary.set(f"本次{self.operation} · 正在读取所选公告来源")
        self.current_source.set("")
        self.start_button.configure(state="disabled")
        self.stop_button.configure(text=f"中断{self.operation}", state="normal")
        self._refresh_result_buttons()
        self._set_status(f"{self.operation}中", "Running")
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled", takefocus=False)
        self.log_empty.configure(text=f"正在准备{self.operation}…")
        self.log_empty.place(x=11, y=10)
        if not self.wide_layout:
            self._layout_workspace(reset=True)
        Thread(target=self._collect, args=(settings, sources, stop, target), daemon=True).start()
        self.after(100, self._poll)

    def _interrupt(self) -> None:
        if self.stop is not None:
            self.stop.set()
            self.stop_button.configure(state="disabled")
            self._set_status("中断中", "Warning")
            self.task_summary.set(f"本次{self.operation} · 正在保存已取得的结果")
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
        self.task_result = None
        self.task_batch = self.batch_selector.get()
        self.task_summary.set(f"本次智能排除 · 批次 {self.task_batch}")
        self.current_source.set("")
        self.start_button.configure(state="disabled")
        self.stop_button.configure(text="中断智能排除", state="normal")
        self._refresh_result_buttons()
        self._set_status("智能排除中", "Running")
        if not self.model_settings.api_key:
            self._log(LogMessage("尚未填写 API 密钥。可在「模型设置」中填写后重新运行智能排除。", LogLevel.WARNING))
        self._log(f"开始智能排除 · {self.result.name}")
        if not self.wide_layout:
            self._layout_workspace(reset=True)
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
                self.current_source.set("")
                self.stop_button.configure(text="中断采集", state="disabled")
                self.start_button.configure(state="normal")
                if isinstance(event, CollectionResult):
                    self.task_result = event
                    batch = f"〔{_run_label(event.batch_id)}〕" if event.batch_id else ""
                    saved = "已追加" if self.operation == "补采" else "已保存初筛"
                    summary = f"本次{self.operation}{batch} · {saved} {event.row_count} 条"
                    if event.failed_sources:
                        summary += f" · 未完成：{'、'.join(event.failed_sources)}"
                    self.task_summary.set(summary)
                    self._refresh_batches(event.batch_id)
                    style = "Done" if event.status is CollectionStatus.COMPLETE else "Warning"
                    self._set_status(event.status.value, style)
                    retry_sources = "、".join(name for name in event.failed_sources if name in RETRY_SOURCES)
                    if retry_sources:
                        self._log(LogMessage(
                            f"{retry_sources}采集未完成，建议等待 5 秒后重新点击「开始采集」。",
                            LogLevel.WARNING,
                        ))
                elif isinstance(event, ExclusionResult):
                    self.task_result = event
                    self._refresh_rounds(event.refined_workbook)
                    selected = self.exclusion_result
                    round_label = (f" · 轮次 {self.round_selector.get()}"
                                   if selected is not None and selected.refined_workbook == event.refined_workbook
                                   else "")
                    self.task_summary.set(
                        f"本次智能排除 · 批次 {self.task_batch}{round_label} · 排除与精筛结果已保存"
                        f" · 排除 {event.excluded_count} 条 · 未完成判断 {event.undecided_count} 条"
                    )
                    if stop_requested or event.interrupted:
                        self._set_status("智能排除已中断", "Warning")
                    else:
                        self._set_status("智能排除完成", "Warning" if event.undecided_count else "Done")
                else:
                    self._set_status(f"{self.operation}失败", "Error")
                    next_action = {"采集": "检查采集设置", "补采": "检查补采设置及初筛工作簿",
                                   "智能排除": "检查模型设置"}[self.operation]
                    self.task_summary.set(f"本次{self.operation}失败 · 查看运行日志，{next_action}后可重试。")
                    self._log(LogMessage(f"{self.operation}失败：{event}", LogLevel.ERROR))
                self._refresh_result_buttons()
                if not self.wide_layout:
                    self._layout_workspace(reset=True)
                return
        except Empty:
            self.after(100, self._poll)

    def _set_status(self, text: str, style: str) -> None:
        self.status.set(text)
        self.status_badge.configure(style=f"{style}.TLabel")

    def _log(self, message: str) -> None:
        if isinstance(message, SourceProgressMessage):
            self.current_source.set(f"当前来源 · {message.source}")
        self.log_empty.place_forget()
        follow = self.log.yview()[1] >= 1.0
        tags = (message.level,) if isinstance(message, LogMessage) else ()
        self.log.configure(state="normal")
        self.log.insert("end", message + "\n", tags)
        self.log.configure(state="disabled", takefocus=True)
        if follow:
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
    scale = root.winfo_fpixels("1i") / 96
    root.minsize(round(480 * scale), round(440 * scale))
    width = min(round(1100 * scale), root.winfo_screenwidth() - 48)
    height = min(round(740 * scale), root.winfo_screenheight() - 100)
    root.geometry(f"{width}x{height}")
    CollectorWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
