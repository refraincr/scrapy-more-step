"""Shared styles for the Windows desktop windows."""

import tkinter as tk
from tkinter import ttk

BACKGROUND = "#F1F4F3"
SURFACE = "#FCFDFB"
INSET = "#F5F7F6"
INK = "#172B2B"
MUTED = "#4C6360"
BORDER = "#CBD7D3"
CONTROL_BORDER = "#7C918B"
ACCENT = "#17625D"
TINT = "#E5EFEB"
DISABLED = "#EAF0EE"
FONT = "Microsoft YaHei UI"

STATUS_COLORS = {
    "Ready": (DISABLED, MUTED),
    "Running": (TINT, ACCENT),
    "Done": ("#E6F3E9", "#236042"),
    "Warning": ("#FFF1DA", "#805012"),
    "Error": ("#FCEBEC", "#912D3D"),
}


def _configure_checkbutton(root: tk.Tk, style: ttk.Style, scale: float) -> None:
    style.configure("TCheckbutton", padding=(0, 2))
    style.map("TCheckbutton", foreground=[("active", ACCENT)])
    element = "Collector.Checkbutton.indicator"
    if element in style.element_names():
        return

    checkmark = (
        "            ",
        "            ",
        "            ",
        "         #  ",
        "        ##  ",
        "  #    ##   ",
        "  ##  ##    ",
        "   ####     ",
        "    ##      ",
        "            ",
        "            ",
        "            ",
    )
    size = max(3, round(len(checkmark) * scale))
    border = max(1, round(scale))
    pixels = [int((pixel + 0.5) * len(checkmark) / size) for pixel in range(border, size - border)]

    def indicator(state: str, fill: str, mark: str | None = None) -> str:
        rows = tuple(tuple(mark if mark and checkmark[y][x] == "#" else fill for x in pixels) for y in pixels)
        # The Tk interpreter owns these images for as long as the theme can use them.
        name = f"collector_checkbox_{state}"
        root.tk.call("image", "create", "photo", name, "-width", size, "-height", size)
        root.tk.call(name, "put", CONTROL_BORDER, "-to", 0, 0, size, size)
        root.tk.call(name, "put", rows, "-to", border, border)
        return name

    style.element_create(
        element, "image", indicator("empty", SURFACE),
        ("disabled", "selected", indicator("disabled_selected", DISABLED, MUTED)),
        ("disabled", indicator("disabled", DISABLED)),
        ("selected", indicator("selected", ACCENT, SURFACE)),
        ("active", indicator("active", INSET)),
        width=size + round(6 * scale), sticky="w",
    )
    style.layout("TCheckbutton", [
        ("Checkbutton.padding", {"sticky": "nswe", "children": [
            (element, {"side": "left"}),
            ("Checkbutton.focus", {"side": "left", "sticky": "w", "children": [
                ("Checkbutton.label", {"sticky": "nswe"}),
            ]}),
        ]}),
    ])


def configure_theme(root: tk.Tk) -> None:
    root.configure(background=BACKGROUND)
    style = ttk.Style(root)
    style.theme_use("clam")
    scale = root.winfo_fpixels("1i") / 96
    style.configure(".", font=(FONT, 10), foreground=INK, background=SURFACE,
                    bordercolor=BORDER, lightcolor=SURFACE, darkcolor=SURFACE,
                    focuscolor=ACCENT, focusthickness=1)
    style.configure("App.TFrame", background=BACKGROUND)
    style.configure("Panel.TFrame", background=SURFACE, borderwidth=1, relief="solid", bordercolor=BORDER)
    style.configure("AppTitle.TLabel", background=BACKGROUND, font=(FONT, 18, "bold"))
    style.configure("DialogTitle.TLabel", background=BACKGROUND, font=(FONT, 17, "bold"))
    style.configure("DialogHint.TLabel", background=BACKGROUND, foreground=MUTED, font=(FONT, 9))
    style.configure("Section.TLabel", font=(FONT, 12, "bold"))
    style.configure("Hint.TLabel", foreground=MUTED, font=(FONT, 9))
    style.configure("InsetHint.TLabel", background=INSET, foreground=MUTED, font=(FONT, 9))
    style.configure("DialogError.TLabel", background=STATUS_COLORS["Error"][0],
                    foreground=STATUS_COLORS["Error"][1], font=(FONT, 9), padding=(8, 6))
    for name, (background, foreground) in STATUS_COLORS.items():
        style.configure(f"{name}.TLabel", background=background, foreground=foreground,
                        font=(FONT, 9, "bold"), padding=(9, 4))

    style.configure("TButton", padding=(12, 5), relief="solid", anchor="center", bordercolor=CONTROL_BORDER)
    style.map("TButton",
              background=[("disabled", DISABLED), ("pressed", TINT), ("active", INSET)],
              foreground=[("disabled", MUTED)],
              bordercolor=[("focus", ACCENT), ("disabled", DISABLED)])
    style.configure("Primary.TButton", background=ACCENT, foreground=SURFACE,
                    bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT,
                    focuscolor=SURFACE, font=(FONT, 10, "bold"), padding=(14, 6))
    style.map("Primary.TButton",
              background=[("disabled", DISABLED), ("pressed", "#114844"), ("active", "#135550")],
              foreground=[("disabled", MUTED)],
              bordercolor=[("disabled", BORDER), ("focus", ACCENT)])
    style.configure("Footer.TButton", padding=(12, 6))
    _configure_checkbutton(root, style, scale)
    style.configure("TEntry", fieldbackground=INSET, padding=(7, 4), insertcolor=INK)
    style.configure("TSpinbox", fieldbackground=INSET, padding=(7, 2), insertcolor=INK,
                    arrowsize=round(10 * scale), arrowcolor=MUTED)
    style.configure("TCombobox", fieldbackground=INSET, padding=(6, 3), arrowcolor=MUTED,
                    arrowsize=round(12 * scale))
    for widget in ("TEntry", "TSpinbox", "TCombobox"):
        style.configure(widget, bordercolor=CONTROL_BORDER, selectbackground=ACCENT, selectforeground=SURFACE)
        style.map(widget, bordercolor=[("disabled", BORDER), ("focus", ACCENT)])
    for widget in ("TEntry", "TSpinbox"):
        style.map(widget, fieldbackground=[("disabled", DISABLED)], foreground=[("disabled", MUTED)])
    style.map("TCombobox", fieldbackground=[("disabled", DISABLED), ("readonly", INSET)],
              foreground=[("disabled", MUTED)], selectbackground=[("readonly", ACCENT)],
              selectforeground=[("readonly", SURFACE)])
    root.option_add("*TCombobox*Listbox.font", (FONT, 10))
    root.option_add("*TCombobox*Listbox.background", SURFACE)
    root.option_add("*TCombobox*Listbox.foreground", INK)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    root.option_add("*TCombobox*Listbox.selectForeground", SURFACE)
    style.configure("TSeparator", background=BORDER)
    style.configure("Vertical.TScrollbar", background=BORDER, troughcolor=INSET,
                    bordercolor=INSET, arrowcolor=MUTED, relief="flat", arrowsize=round(11 * scale))
    style.map("Vertical.TScrollbar", background=[("pressed", CONTROL_BORDER), ("active", TINT)])
