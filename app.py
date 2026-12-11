"""Small desktop interface for the Player 3 downloader. No extra dependencies."""

import json
import logging
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from download_video import BUNDLED, Player3, ROOT, normalized_audio
from terminal_theme import BACKGROUND, MUTED, RED, TEAL, TerminalTheme, dark_titlebar


DEFAULT_URL = "https://uakinogo.is/1629-dekster.html"
OUTPUT = ROOT / "downloads"
HIDDEN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def audio_options(masters, quality):
    """Only offer tracks belonging to the selected quality's audio group."""
    names = {}
    for _, master in masters:
        groups = {v.audio_group for v in master.videos if v.quality == quality}
        for audio in master.audios:
            if audio.group in groups:
                name = re.sub(r"^\s*\d+[.)]\s*", "", audio.name)
                names.setdefault(normalized_audio(name), name)
    return list(names.values())


class App:
    WINDOW_TITLE = "Скачать серию"
    HEADING_TEXT = "Скачать серию"
    DOWNLOAD_TEXT = "Скачать серию"
    SUCCESS_TEXT = "Готово! Видео сохранено в папку downloads."
    FAILURE_TEXT = "Не удалось скачать серию. Проверьте интернет и повторите попытку."
    OUTPUT_DIR = OUTPUT
    SCRIPT_NAME = "download_video.py"
    SELECTION_FILE = ROOT / ".cache" / "video-selection.json"
    SHOW_QUALITY = True

    def __init__(self, root, auto_load=True):
        self.root = root
        self.events = queue.Queue()
        self.client = None
        self.loaded_url = ""
        self.cache = {}
        self.stream_jobs = set()
        self.selected_episode = None
        self.masters = []
        self.busy = False
        self.stream_loading = False
        self.tool_windows = {}
        self.process = None
        self.cancelled = False
        self.closed = False
        self.last_error = ""
        self.hybrid_progress = False
        self.last_selection = self._load_selection()
        self.previous_audio = ""
        self.restoring_audio = False
        self.url = tk.StringVar(value=self.last_selection.get("url", DEFAULT_URL))
        self.season = tk.StringVar()
        self.episode = tk.StringVar()
        self.quality = tk.StringVar()
        self.audio = tk.StringVar()
        self.status = tk.StringVar(value="Вставьте ссылку на сериал и нажмите «Найти».")
        self.subtitle = tk.StringVar(value="Выберите серию — остальное сделаем за вас.")
        self._build()
        self.url.trace_add("write", lambda *_: self._sync())
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.poll_timer = self.root.after(100, self._poll)
        self.auto_timer = self.root.after(1, self.load_catalog) if auto_load else None

    def _load_selection(self):
        try:
            selection = json.loads(self.SELECTION_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(selection, dict):
            return {}
        if not all(isinstance(selection.get(key), str) for key in ("url", "season", "episode", "audio")):
            return {}
        return selection if selection["url"].startswith(("https://", "http://")) else {}

    def _remember_selection(self, audio):
        if not self.loaded_url or self.url.get().strip() != self.loaded_url:
            return
        selection = {"url": self.loaded_url, "season": self.season.get(),
                     "episode": self.episode.get(), "audio": audio}
        if selection == self.last_selection:
            return
        temporary = None
        try:
            self.SELECTION_FILE.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                             dir=self.SELECTION_FILE.parent) as file:
                temporary = Path(file.name)
                json.dump(selection, file, ensure_ascii=False)
            temporary.replace(self.SELECTION_FILE)
            self.last_selection = selection
        except OSError as exc:
            logging.getLogger(__name__).warning("Не удалось сохранить выбор: %s", exc)
        finally:
            if temporary is not None and temporary.exists():
                try:
                    temporary.unlink()
                except OSError:
                    pass

    def _build(self):
        self.root.title(self.WINDOW_TITLE)
        self.root.geometry("740x706")
        self.root.minsize(600, 706)
        self.root.configure(bg=BACKGROUND)
        self.root.option_add("*Font", "{Segoe UI} 11")
        self.root.option_add("*TCombobox*Listbox.font", "{Segoe UI} 11")
        self.root.option_add("*TCombobox*Listbox.background", "#29232b")
        self.root.option_add("*TCombobox*Listbox.foreground", "#f8f2f4")
        self.root.option_add("*TCombobox*Listbox.selectBackground", "#713c49")
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        owner = self.root._root()
        if not hasattr(owner, "terminal_theme"):
            owner.terminal_theme = TerminalTheme(owner)
        theme = self.theme = owner.terminal_theme
        self.download_icon = theme.icon("download", "#d8fff1", 22)
        self.stop_icon = theme.icon("stop", "#d8fff1", 22)

        rail = ttk.Frame(self.root, style="Rail.TFrame", padding=(28, 10))
        rail.pack(fill="x")
        ttk.Label(rail, text="DEXTER // MIAMI METRO MEDIA TERMINAL", style="Rail.TLabel",
                  font=("Segoe UI", 9, "bold")).pack(side="left")
        theme.heading(self.root, self.HEADING_TEXT, self.subtitle).pack(fill="x")

        body = ttk.Frame(self.root, padding=(28, 8, 28, 12))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        ttk.Label(body, text="Ссылка на сериал", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 8))
        link_row = ttk.Frame(body)
        link_row.grid(row=1, column=0, sticky="ew")
        link_row.columnconfigure(0, weight=1)
        self.url_entry = ttk.Entry(link_row, textvariable=self.url)
        self.url_entry.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        self.url_entry.bind("<Return>", lambda _: self.load_catalog())
        self.find_button = ttk.Button(link_row, text="Найти", command=self.load_catalog,
                                      style="Search.TButton", image=theme.icon("search", RED), compound="left")
        self.find_button.grid(row=0, column=1, sticky="ns")

        selectors = ttk.Frame(body)
        selectors.grid(row=2, column=0, sticky="ew", pady=(22, 10))
        for column in range(3 if self.SHOW_QUALITY else 2):
            selectors.columnconfigure(column, weight=1, uniform="choices")
        self.season_box = self._combo(selectors, "Сезон", self.season,
                                      lambda: self.change_season(remember=True), column=0, gap=10)
        self.episode_box = self._combo(selectors, "Серия", self.episode, lambda: self.load_streams(remember=True),
                                       column=1, gap=10 if self.SHOW_QUALITY else 0)
        if self.SHOW_QUALITY:
            self.quality_box = self._combo(selectors, "Качество", self.quality, self._quality_changed, column=2)
        else:
            self.quality_box = ttk.Combobox(selectors, textvariable=self.quality)
        self.audio_box = self._combo(body, "Озвучка", self.audio, self._audio_changed, row=3)

        self.download_button = ttk.Button(body, text=self.DOWNLOAD_TEXT, style="Primary.TButton",
                                          image=self.download_icon, compound="left", command=self.download)
        self.download_button.grid(row=4, column=0, sticky="ew", pady=(22, 0))
        self.progress = ttk.Progressbar(body, maximum=100)
        self.progress.grid(row=5, column=0, sticky="ew", pady=(21, 10))
        status_row = ttk.Frame(body)
        status_row.grid(row=6, column=0, sticky="new")
        status_row.columnconfigure(1, weight=1)
        self.status_icons = {name: theme.icon(name, color, 18)
                             for name, color in (("check", TEAL), ("dot", MUTED), ("alert", RED))}
        self.status_icon = ttk.Label(status_row, image=self.status_icons["dot"])
        self.status_icon.grid(row=0, column=0, sticky="nw", padx=(0, 8), pady=(2, 0))
        self.status_label = ttk.Label(status_row, textvariable=self.status, style="Muted.TLabel", wraplength=530)
        self.status_label.grid(row=0, column=1, sticky="w")
        body.bind("<Configure>", self._resize_status)
        self.status.trace_add("write", self._show_status_icon)
        body.rowconfigure(6, weight=1)

        footer = ttk.Frame(self.root, style="Footer.TFrame", padding=(28, 12))
        footer.pack(side="bottom", fill="x", before=body)
        ttk.Label(footer, text=f"  Сохраняем в {self.OUTPUT_DIR.name}", style="Footer.TLabel",
                  image=theme.icon("folder", MUTED, 18), compound="left").pack(side="left")
        ttk.Button(footer, text="Открыть папку ↗", style="Link.TButton", command=self.open_folder).pack(side="right")
        if BUNDLED:
            self._install_tools_menu()
        self.root.bind("<Map>", lambda event: dark_titlebar(self.root) if event.widget is self.root else None)
        self._sync()

    def _install_tools_menu(self):
        menu = tk.Menu(self.root)
        tools = tk.Menu(menu, tearoff=False)
        items = [("Синхронизация звука", "--sync")]
        if not self.SHOW_QUALITY:
            items.insert(0, ("Скачать видео", "--video"))
        else:
            items.insert(0, ("Скачать озвучку", "--audio"))
        for label, mode in items:
            tools.add_command(label=label, command=lambda mode=mode: self._open_tool(mode))
        menu.add_cascade(label="Инструменты", menu=tools)
        self.root.configure(menu=menu)

    def _open_tool(self, mode):
        current_mode = "--video" if self.SHOW_QUALITY else "--audio"
        owner = self.root._root()
        if self.root is not owner:
            if mode == owner.toolbox_mode:
                owner.deiconify()
                owner.lift()
                owner.focus_set()
                return
            owner.open_terminal_tool(mode)
            return
        owner.toolbox_mode = current_mode
        owner.open_terminal_tool = self._open_tool
        existing = self.tool_windows.get(mode)
        if existing is not None and existing[0].winfo_exists():
            existing[0].deiconify()
            existing[0].lift()
            existing[0].focus_set()
            return
        window = tk.Toplevel(owner)
        if mode == "--sync":
            from sync_audio import build_window
            build_window(window)
            close = window.destroy
        elif mode == "--audio":
            from audio_app import AudioApp
            close = AudioApp(window).close
        else:
            close = App(window).close
        self.tool_windows[mode] = window, close

    def _combo(self, parent, label, variable, callback, *, row=0, column=0, gap=0):
        card = ttk.Frame(parent, style="Card.TFrame", padding=(14, 10))
        card.grid(row=row, column=column, sticky="ew", padx=(0, gap))
        ttk.Label(card, text=label, style="Card.TLabel").pack(anchor="w", pady=(0, 7))
        box = ttk.Combobox(card, textvariable=variable, state="disabled", width=8)
        box.pack(fill="x")
        box.bind("<<ComboboxSelected>>", lambda _: callback())
        return box

    def _resize_status(self, event):
        width = max(160, event.width - 86)
        if int(self.status_label["wraplength"]) != width:
            self.status_label.configure(wraplength=width)

    def _show_status_icon(self, *_):
        message = self.status.get()
        ready = message.startswith(("Всё готово", "Готово!"))
        error = message.startswith(("Не удалось", "Ошибка:"))
        self.status_icon.configure(image=self.status_icons["check" if ready else "alert" if error else "dot"])

    def _sync(self):
        free = not self.busy and self.process is None
        can_navigate = (free or self.stream_loading) and self.process is None
        valid_page = self.client is not None and self.url.get().strip() == self.loaded_url
        self.url_entry.configure(state="normal" if can_navigate else "disabled")
        self.find_button.configure(state="normal" if can_navigate and self.url.get().strip() else "disabled")
        for widget, variable, enabled in (
            (self.season_box, self.season, can_navigate), (self.episode_box, self.episode, can_navigate),
            (self.quality_box, self.quality, free), (self.audio_box, self.audio, free),
        ):
            widget.configure(state="readonly" if enabled and valid_page and variable.get() else "disabled")
        self.download_button.configure(
            text="Остановить" if self.process is not None else self.DOWNLOAD_TEXT,
            image=self.stop_icon if self.process is not None else self.download_icon,
            state="normal" if self.process is not None or (free and valid_page and self.audio.get()) else "disabled")

    def _work(self, event, function, message):
        self.busy = True
        self.status.set(message)
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self._sync()

        def run():
            try:
                self.events.put((event, function()))
            except Exception as exc:
                self.events.put(("error", str(exc)))

        threading.Thread(target=run, daemon=True).start()

    def load_catalog(self):
        if (self.busy and not self.stream_loading) or self.process is not None or not self.url.get().strip():
            return
        url = self.url.get().strip()
        self.client = None
        self.stream_loading = False
        self.selected_episode = None
        self.stream_jobs.clear()
        self.loaded_url = ""
        self.cache.clear()
        self.masters = []
        for variable in (self.season, self.episode, self.quality, self.audio):
            variable.set("")
        self._work("catalog", lambda: Player3(url), "Ищем сезоны и серии…")

    def _catalog_ready(self, client):
        self.client = client
        self.loaded_url = client.page_url
        self.subtitle.set(str(client.content.get("title") or client.content.get("slug") or "Сериал найден"))
        seasons = sorted({int(e["season"]["order"]) for e in client.episodes if e.get("episodeVariants")})
        if not seasons:
            raise ValueError("В Плеере 3 пока нет доступных серий.")
        values = [str(n) for n in seasons]
        self.season_box["values"] = values
        saved = self.last_selection if self.last_selection.get("url") == self.loaded_url else {}
        season = saved.get("season")
        preferred = "4" if self.loaded_url == DEFAULT_URL else None
        if season in values:
            preferred = saved["episode"]
        self.season.set(season if season in values else values[0])
        self.previous_audio = saved.get("audio", "")
        self.restoring_audio = bool(self.previous_audio)
        self.change_season(preferred=preferred)

    def change_season(self, preferred=None, *, remember=False):
        numbers = sorted({int(e["order"]) for e in self.client.episodes
                          if str(e["season"]["order"]) == self.season.get() and e.get("episodeVariants")})
        values = [str(n) for n in numbers]
        self.episode_box["values"] = values
        self.episode.set(preferred if preferred in values else values[0])
        self.load_streams(remember=remember)

    def load_streams(self, *, remember=False):
        episode = next(e for e in self.client.episodes
                       if str(e["season"]["order"]) == self.season.get() and str(e["order"]) == self.episode.get())
        self.masters = []
        self.quality.set("")
        if not self.restoring_audio and self.audio.get():
            self.previous_audio = self.audio.get()
        if remember:
            self._remember_selection(self.previous_audio)
        self.audio.set("")
        key = self.selected_episode = episode["id"]
        if key in self.cache:
            self._stop_stream_progress()
            self._streams_ready((key, self.cache[key]))
            self._prefetch_next()
        else:
            self.busy = self.stream_loading = True
            self.status.set("Проверяем качество и озвучки…")
            self.progress.configure(mode="indeterminate")
            self.progress.start(12)
            self._sync()
            self._request_streams(episode)

    def _request_streams(self, episode):
        client, key = self.client, episode["id"]
        if key in self.stream_jobs:
            return
        self.stream_jobs.add(key)

        def read_streams():
            masters = []
            try:
                for item in client.masters(episode, quick=True):
                    masters.append(item)
                    self.events.put(("stream_partial", (client, key, list(masters))))
                self.events.put(("stream_done", (client, key, masters)))
            except Exception as exc:
                self.events.put(("stream_error", (client, key, str(exc))))

        threading.Thread(target=read_streams, daemon=True).start()

    def _stop_stream_progress(self):
        self.busy = self.stream_loading = False
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)

    def _prefetch_next(self):
        if (self.stream_jobs or self.client is None or not hasattr(self.client, "masters")
                or self.url.get().strip() != self.loaded_url):
            return
        current = int(self.episode.get())
        season = self.season.get()
        candidates = [episode for episode in self.client.episodes
                      if str(episode["season"]["order"]) == season and episode.get("episodeVariants")
                      and int(episode["order"]) > current]
        next_episode = min(candidates, key=lambda episode: int(episode["order"]), default=None)
        if next_episode is not None and next_episode["id"] not in self.cache:
            self._request_streams(next_episode)

    def _streams_ready(self, result, cache=True):
        key, masters = result
        if cache:
            self.cache[key] = masters
        self.masters = masters
        qualities = sorted({v.quality for _, m in masters for v in m.videos
                            if any(a.group == v.audio_group for a in m.audios)}, reverse=True)
        if not qualities:
            raise ValueError("У этой серии не найдены доступные видео и озвучки.")
        values = [f"{q}p" for q in qualities]
        previous_quality = self.quality.get()
        self.quality_box["values"] = values
        quality = int(previous_quality.removesuffix("p")) if previous_quality in values else (
            1080 if 1080 in qualities else qualities[0])
        if self.restoring_audio:
            # A remembered voice can belong to a different quality or arrive in a later result.
            wanted = normalized_audio(self.previous_audio)
            matching = [q for q in qualities if any(normalized_audio(name) == wanted
                                                    for name in audio_options(masters, q))]
            if matching and quality not in matching:
                quality = matching[0]
            if cache:
                self.restoring_audio = False
        self.quality.set(f"{quality}p")
        self.change_quality()

    def _quality_changed(self):
        self.restoring_audio = False
        self.change_quality()

    def change_quality(self):
        names = audio_options(self.masters, int(self.quality.get().removesuffix("p")))
        saved = self.previous_audio
        previous = saved if any(normalized_audio(n) == normalized_audio(saved) for n in names) else self.audio.get()
        preferred = next((n for n in names if normalized_audio(n) == normalized_audio(previous)), None)
        preferred = preferred or next((n for n in names if "novafilm" in n.casefold() and "ac3" not in n.casefold()), None)
        self.audio_box["values"] = names
        self.audio.set(preferred or (names[0] if names else ""))
        self.status.set("Всё готово к скачиванию." if names else "Для этого качества нет доступной озвучки.")
        self._sync()

    def _audio_changed(self, event=None):
        self.previous_audio = ""
        self.restoring_audio = False
        self._remember_selection(self.audio.get())
        self._sync()

    def download(self):
        if self.process is not None:
            self.cancelled = True
            self.status.set("Останавливаем… Повторное скачивание продолжит загрузку.")
            self._stop_process()
            return
        if self.busy or not self.audio.get() or self.url.get().strip() != self.loaded_url:
            return
        self._remember_selection(self.audio.get())
        if BUNDLED:
            runner = [sys.executable, "--worker", self.SCRIPT_NAME]
        else:
            python = Path(sys.executable)
            if python.name.lower() == "pythonw.exe":
                python = python.with_name("python.exe")
            runner = [str(python), str(ROOT / self.SCRIPT_NAME)]
        command = [*runner, self.loaded_url,
                   "--season", self.season.get(), "--episode", self.episode.get(),
                   "--quality", self.quality.get().removesuffix("p"), "--audio", self.audio.get(),
                   "--output", str(self.OUTPUT_DIR)]
        self.cancelled = False
        self.last_error = ""
        self.hybrid_progress = False
        try:
            self.process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                                            creationflags=HIDDEN)
        except OSError as exc:
            self._error(str(exc))
            return
        process = self.process
        self.progress.configure(mode="determinate", value=0)
        self.status.set("Подготавливаем скачивание…")
        self._sync()

        def read_output():
            try:
                for line in process.stdout:
                    self.events.put(("line", line.strip()))
            finally:
                process.stdout.close()
                self.events.put(("finished", process.wait()))

        threading.Thread(target=read_output, daemon=True).start()

    def _download_line(self, line):
        if line.startswith("Этап: озвучка из Default"):
            self.hybrid_progress = True
            self.progress["value"] = 0
            self.status.set("Скачиваем озвучку…")
            return
        if line.startswith("Этап: видео"):
            self.status.set("Скачиваем видео…")
            return
        if line.startswith("Повторное подключение"):
            self.status.set(line.replace("Повторное подключение", "Переподключаемся", 1))
            return
        match = re.match(r"(Видео|Озвучка): ([\d.]+) MiB, фрагменты (\d+)/(\d+)", line)
        if match:
            label, size, done, total = match.groups()
            fraction = int(done) / int(total) if int(total) else 1
            if self.hybrid_progress:
                base, weight = (15, 80) if label == "Видео" else (0, 15)
            else:
                base, weight = (0, 90) if label == "Видео" else (90, 7)
            self.progress["value"] = max(float(self.progress["value"]), base + weight * fraction)
            self.status.set(f"{label}: {fraction:.0%}  ·  {float(size):.0f} МБ")
        elif line.startswith("Объединение"):
            self.progress["value"] = 98
            self.status.set("Собираем видео и озвучку…")
        elif line.startswith("Проверка"):
            self.progress["value"] = 99
            self.status.set("Проверяем готовый файл…")
        elif line.startswith("Сопоставляем"):
            self.status.set("Сопоставляем кадры для синхронизации звука…")
        elif line.startswith("Создаём синхронизированную"):
            self.status.set("Исправляем звук в копии файла…")
        elif line.startswith(("Ошибка:", "ERROR:")):
            self.last_error = line

    def _finished(self, code):
        self.process = None
        if self.cancelled:
            self.status.set("Остановлено. Нажмите «Скачать серию», чтобы продолжить.")
        elif code == 0:
            self.progress["value"] = 100
            self.status.set(self.SUCCESS_TEXT)
        else:
            self._error(self.last_error or self.FAILURE_TEXT)
        self._sync()

    def _error(self, message):
        self.status.set(message[:200])
        self._sync()

    def _poll(self):
        if self.closed:
            return
        try:
            while True:
                event, payload = self.events.get_nowait()
                if event in ("stream_partial", "stream_done", "stream_error"):
                    client, key, result = payload
                    if client is not self.client:
                        continue
                    if event != "stream_partial":
                        self.stream_jobs.discard(key)
                    if event == "stream_done" and result:
                        self.cache[key] = result
                    if self.process is not None or key != self.selected_episode:
                        continue
                    try:
                        if event == "stream_error":
                            self._stop_stream_progress()
                            if self.masters:
                                self.status.set("Некоторые озвучки недоступны. Остальные можно выбрать.")
                            else:
                                self._error(result)
                        else:
                            finished = event == "stream_done"
                            if not finished and not any(master.videos and master.audios for _, master in result):
                                continue
                            self._stop_stream_progress()
                            if not finished or self.restoring_audio or result != self.masters:
                                self._streams_ready((key, result), cache=finished and bool(result))
                            self.status.set("Всё готово к скачиванию." if finished else "Ищем дополнительные озвучки…")
                            if finished:
                                self._prefetch_next()
                    except Exception as exc:
                        self._error(str(exc))
                    self._sync()
                    continue
                if event in ("catalog", "streams", "error"):
                    self.busy = False
                    self.progress.stop()
                    self.progress.configure(mode="determinate", value=0)
                try:
                    if event == "catalog":
                        self._catalog_ready(payload)
                    elif event == "streams":
                        self._streams_ready(payload)
                    elif event == "error":
                        self._error(payload)
                    elif event == "line":
                        self._download_line(payload)
                    elif event == "finished":
                        self._finished(payload)
                except Exception as exc:
                    self._error(str(exc))
                self._sync()
        except queue.Empty:
            pass
        self.poll_timer = self.root.after(35 if self.busy or self.process is not None else 100, self._poll)

    def open_folder(self):
        self.OUTPUT_DIR.mkdir(exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(self.OUTPUT_DIR))
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(self.OUTPUT_DIR)])
        except OSError as exc:
            messagebox.showerror("Не удалось открыть папку", str(exc), parent=self.root)

    def _stop_process(self):
        if self.process is None or self.process.poll() is not None:
            return
        if os.name == "nt":
            # Only stop the child we launched, including its FFmpeg process.
            subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=HIDDEN)
        else:
            self.process.terminate()

    def close(self):
        for window, close in self.tool_windows.values():
            if window.winfo_exists():
                close()
        self.closed = True
        self.root.after_cancel(self.poll_timer)
        if self.auto_timer is not None:
            self.root.after_cancel(self.auto_timer)
        self._stop_process()
        self.root.destroy()


def main():
    if os.name == "nt":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    # pythonw has no console; keep diagnostic output available if something goes wrong.
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / "app.log").open("a", encoding="utf-8", buffering=1) as log:
        if sys.stdout is None:
            sys.stdout = log
        if sys.stderr is None:
            sys.stderr = log
        root = tk.Tk()
        App(root)
        root.mainloop()


if __name__ == "__main__":
    main()
