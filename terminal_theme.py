"""Tk styles for the dark Miami Metro terminal interface."""

import math
import os
import tkinter as tk
from tkinter import ttk


BACKGROUND = "#100e11"
PANEL = "#211b20"
TEXT = "#f8f2f4"
MUTED = "#baaeb4"
RED = "#f18d91"
TEAL = "#83d8bd"
CHROME = "#21191d"


def _rgb(color):
    return tuple(int(color[index:index + 2], 16) for index in (1, 3, 5))


def _mix(first, second, fraction):
    return tuple(round(a + (b - a) * fraction) for a, b in zip(first, second))


def _hex(color):
    return "#%02x%02x%02x" % color


class TerminalTheme:
    def __init__(self, root):
        self.root = root
        self.images = []
        self.icons = {}
        self.style = ttk.Style(root)
        self.style.theme_create("metro-terminal", parent="clam")
        self.style.theme_use("metro-terminal")
        self._configure_styles()

    def _surface(self, top, bottom, outline, *, height=48, radius=9):
        width = 2 * radius + 3
        top, bottom, outline = map(_rgb, (top, bottom, outline))
        middle = _mix(top, bottom, 0.5)
        image = tk.PhotoImage(master=self.root, width=width, height=height)
        rows = []
        corners = []
        for y in range(height):
            row = []
            if y < radius:
                fill = _mix(top, middle, y / radius)
            elif y >= height - radius:
                fill = _mix(bottom, middle, (height - 1 - y) / radius)
            else:
                fill = middle
            for x in range(width):
                dx = max(radius - x - 0.5, x + 0.5 - (width - radius), 0)
                dy = max(radius - y - 0.5, y + 0.5 - (height - radius), 0)
                distance = math.hypot(dx, dy)
                if distance >= radius:
                    corners.append((x, y))
                at_edge = x in (0, width - 1) or y in (0, height - 1) or distance >= radius - 1
                row.append(_hex(outline if at_edge else fill))
            rows.append("{" + " ".join(row) + "}")
        image.put(" ".join(rows))
        for x, y in corners:
            image.transparency_set(x, y, True)
        self.images.append(image)
        return image

    def _element(self, name, normal, *states, height=48, radius=9):
        initial = self._surface(*normal, height=height, radius=radius)
        variants = [(state, self._surface(*colors, height=height, radius=radius)) for state, colors in states]
        self.style.element_create(name, "image", initial, *variants,
                                  border=(radius + 1, radius, radius + 1, radius), padding=1, sticky="nsew")

    def _configure_styles(self):
        style = self.style
        style.configure("TFrame", background=BACKGROUND)
        style.configure("TLabel", background=BACKGROUND, foreground=TEXT)
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("Rail.TFrame", background=CHROME)
        style.configure("Rail.TLabel", background=CHROME, foreground=MUTED)
        style.configure("Card.TLabel", background=PANEL, foreground=MUTED, font=("Segoe UI", 10))
        self._element("Badge.border", ("#421f29", "#321a21", "#8e434e"), height=32, radius=7)
        style.layout("Badge.TLabel", [("Badge.border", {"sticky": "nsew", "children": [
            ("Label.padding", {"sticky": "nsew", "children": [("Label.label", {"sticky": "nsew"})]})
        ]})])
        style.configure("Badge.TLabel", background="#181116", foreground=RED, padding=(9, 2),
                        font=("Segoe UI", 9, "bold"))
        style.configure("Footer.TFrame", background="#21191d")
        style.configure("Footer.TLabel", background="#21191d", foreground=MUTED, font=("Segoe UI", 10))

        self._element("Card.border", ("#251e23", PANEL, "#50434b"))
        style.layout("Card.TFrame", [("Card.border", {"sticky": "nsew"})])

        self._element("TerminalURL.field", ("#302329", "#211b20", "#9a4a53"),
                      ("disabled", ("#251e22", "#201a1e", "#52343d")),
                      ("focus", ("#38252c", "#251c21", "#ec777f")))
        style.layout("TEntry", [("TerminalURL.field", {"sticky": "nsew", "children": [
            ("Entry.padding", {"sticky": "nsew", "children": [("Entry.textarea", {"sticky": "nsew"})]})
        ]})])
        style.configure("TEntry", padding=(13, 9), foreground=TEXT, insertcolor=TEXT, background=BACKGROUND,
                        fieldbackground=BACKGROUND, selectbackground="#713c49", selectforeground=TEXT)
        style.map("TEntry", foreground=[("disabled", "#aea1a9")])

        self._element("TerminalCombo.field", ("#322a32", "#29242b", "#5c4d57"),
                      ("disabled", ("#2a2229", "#241e25", "#40353e")),
                      ("focus", ("#382a34", "#2d242d", "#a85e69")),
                      ("active", ("#382e37", "#2e272f", "#78626e")))
        arrow = self.icon("chevron", MUTED, 16)
        style.element_create("Combobox.downarrow", "image", arrow, width=36, sticky="")
        style.layout("TCombobox", [("TerminalCombo.field", {"sticky": "nsew", "children": [
            ("Combobox.downarrow", {"side": "right", "sticky": "ns"}),
            ("Combobox.padding", {"sticky": "nsew", "children": [("Combobox.textarea", {"sticky": "nsew"})]})
        ]})])
        style.configure("TCombobox", padding=(12, 6, 0, 6), foreground=TEXT, background=PANEL,
                        fieldbackground=PANEL, selectbackground="#30252d", selectforeground=TEXT)
        style.map("TCombobox", fieldbackground=[("readonly", PANEL), ("disabled", PANEL)])
        style.map("TCombobox", foreground=[("disabled", "#9b8e97")])

        self._button("Search", ("#57262f", "#371c23", "#a65460"),
                     ("#42242c", "#2d1d24", "#593640"),
                     ("#6e313d", "#49242f", "#dd7c86"), ("Segoe UI", 11, "bold"), (16, 8))
        self._button("Primary", ("#1b6957", "#123b38", "#4db39b"),
                     ("#233c38", "#1c2b2b", "#395a53"),
                     ("#227b66", "#194d46", "#80d8bc"), ("Segoe UI", 14, "bold"), (20, 9))
        style.configure("Link.TButton", background=CHROME, foreground=RED, borderwidth=0,
                        relief="flat", padding=(5, 4), font=("Segoe UI", 10, "bold"))
        style.map("Link.TButton", background=[("active", "#3b252c")], foreground=[("active", "#ffb0b5")])

        self._element("Horizontal.Progressbar.trough", ("#322932", "#231e25", "#50414c"),
                      height=14, radius=6)
        self._element("Horizontal.Progressbar.pbar", ("#77c9b0", "#308c78", "#478f81"),
                      height=10, radius=4)
        style.configure("Horizontal.TProgressbar", thickness=12, background=BACKGROUND, troughcolor=BACKGROUND)

    def _button(self, name, normal, disabled, hover, font, padding):
        self._element(f"{name}.border", normal, ("disabled", disabled), ("pressed", normal),
                      ("active", hover), ("focus", hover))
        style_name = f"{name}.TButton"
        self.style.layout(style_name, [(f"{name}.border", {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})
        ]})])
        self.style.configure(style_name, background=BACKGROUND, foreground=TEXT, font=font,
                             padding=padding, anchor="center", compound="left")
        self.style.map(style_name, foreground=[("disabled", "#9dafa9" if name == "Primary" else "#b39ba4")])

    def icon(self, name, color, size=20):
        key = (name, color, size)
        if key in self.icons:
            return self.icons[key]
        paths = {
            "chevron": [[(4, 7), (10, 13), (16, 7)]],
            "search": [[(13, 13), (17, 17)], [(14, 8), (13, 4), (10, 2.5), (6, 3),
                        (3, 6), (3, 10), (6, 13), (10, 14), (13, 12), (14, 8)]],
            "download": [[(10, 2), (10, 13)], [(6, 9), (10, 13), (14, 9)],
                         [(3, 12), (3, 17), (17, 17), (17, 12)]],
            "stop": [[(5, 5), (15, 5), (15, 15), (5, 15), (5, 5)]],
            "folder": [[(2, 6), (2, 16), (18, 16), (18, 7), (10, 7), (8, 4), (2, 4), (2, 6), (18, 6)]],
            "check": [[(5, 10), (9, 14), (16, 6)]],
            "dot": [[(10, 8), (10, 12)]],
            "alert": [[(10, 4), (10, 11)], [(10, 15), (10, 15)]],
        }
        image = tk.PhotoImage(master=self.root, width=size, height=size)
        for path in paths[name]:
            for (ax, ay), (bx, by) in zip(path, path[1:]):
                for step in range(2 * size + 1):
                    blend = step / (2 * size)
                    x = round((ax + (bx - ax) * blend) * size / 20)
                    y = round((ay + (by - ay) * blend) * size / 20)
                    image.put(color, to=(x, y, x + 2, y + 2))
        self.images.append(image)
        self.icons[key] = image
        return image

    def heading(self, parent, title, subtitle):
        canvas = tk.Canvas(parent, height=109, bg=BACKGROUND, highlightthickness=0)
        canvas.create_text(27, 24, text=title, anchor="nw", fill=TEXT, font=("Segoe UI", 28, "bold"))
        caption = canvas.create_text(29, 81, text=subtitle.get(), anchor="w", fill=MUTED,
                                     font=("Segoe UI", 12))
        badge = ttk.Label(canvas, text="ПЛЕЕР 3", style="Badge.TLabel")
        emblem = canvas.create_window(0, 30, window=badge, anchor="ne")

        def paint(event):
            canvas.delete("wash")
            tint, base = _rgb("#36171f"), _rgb(BACKGROUND)
            for y in range(0, event.height, 6):
                for x in range(0, event.width, 10):
                    strength = math.exp(-((x - 60) / 280) ** 2 - ((y - 26) / 53) ** 2)
                    canvas.create_rectangle(x, y, x + 10, y + 6, width=0,
                                            fill=_hex(_mix(base, tint, strength)), tags="wash")
            canvas.tag_lower("wash")
            canvas.coords(emblem, event.width - 27, 30)
            width = max(event.width - 60, 1)
            if int(float(canvas.itemcget(caption, "width"))) != width:
                canvas.itemconfigure(caption, width=width)

        canvas.bind("<Configure>", paint)
        subtitle.trace_add("write", lambda *_: canvas.itemconfigure(caption, text=subtitle.get()))
        return canvas


def dark_titlebar(root):
    if os.name != "nt":
        return
    import ctypes

    user32 = ctypes.windll.user32
    user32.GetParent.argtypes = (ctypes.c_void_p,)
    user32.GetParent.restype = ctypes.c_void_p
    window = user32.GetParent(root.winfo_id())
    try:
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
    except (AttributeError, OSError):
        return
    dwm.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint)
    attributes = {
        20: 1,  # Immersive dark mode
        33: 2,  # Rounded corners on Windows 11
        34: int.from_bytes(bytes(_rgb("#554753")), "little"),
        35: int.from_bytes(bytes(_rgb(CHROME)), "little"),
        36: int.from_bytes(bytes(_rgb(TEXT)), "little"),
    }
    for attribute, value in attributes.items():
        setting = ctypes.c_int(value)
        if dwm(window, attribute, ctypes.byref(setting), ctypes.sizeof(setting)) and attribute == 20:
            dwm(window, 19, ctypes.byref(setting), ctypes.sizeof(setting))
