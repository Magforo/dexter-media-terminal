"""Small desktop interface for downloading only a selected audio track."""

import os
import re
import sys
import tkinter as tk

from app import App
from download_video import ROOT, normalized_audio


class AudioApp(App):
    WINDOW_TITLE = "Скачать озвучку"
    HEADING_TEXT = "Скачать озвучку"
    DOWNLOAD_TEXT = "Скачать аудио"
    SUCCESS_TEXT = "Готово! Аудио сохранено в папку audio_downloads."
    FAILURE_TEXT = "Не удалось скачать озвучку. Проверьте интернет и повторите попытку."
    OUTPUT_DIR = ROOT / "audio_downloads"
    SCRIPT_NAME = "download_audio.py"
    SELECTION_FILE = ROOT / ".cache" / "audio-selection.json"
    SHOW_QUALITY = False

    def __init__(self, root, auto_load=True):
        super().__init__(root, auto_load=auto_load)
        self.subtitle.set("Выберите серию и озвучку — видео не сохраняется.")

    def _streams_ready(self, result, cache=True):
        key, masters = result
        if cache:
            self.cache[key] = masters
        self.masters = masters
        names = {}
        qualities = {}
        for _, master in masters:
            for audio in master.audios:
                matching = [video.quality for video in master.videos if video.audio_group == audio.group]
                if not matching:
                    continue
                name = re.sub(r"^\s*\d+[.)]\s*", "", audio.name)
                normalized = normalized_audio(name)
                names.setdefault(normalized, name)
                qualities[normalized] = max(qualities.get(normalized, 0), *matching)
        if not names:
            raise ValueError("У этой серии не найдены доступные озвучки.")
        saved = self.previous_audio
        current = saved if normalized_audio(saved) in names else self.audio.get()
        preferred = names.get(normalized_audio(current))
        preferred = preferred or next((name for name in names.values()
                                       if "novafilm" in name.casefold() and "ac3" not in name.casefold()), None)
        self.audio_box["values"] = list(names.values())
        self.audio.set(preferred or next(iter(names.values())))
        quality = qualities[normalized_audio(self.audio.get())]
        self.quality_box["values"] = [f"{quality}p"]
        self.quality.set(f"{quality}p")
        if cache:
            self.restoring_audio = False
        self.status.set("Всё готово к скачиванию.")
        self._sync()

    def _audio_changed(self, event=None):
        wanted = normalized_audio(self.audio.get())
        qualities = [
            video.quality
            for _, master in self.masters
            for video in master.videos
            if any(audio.group == video.audio_group and normalized_audio(audio.name) == wanted
                   for audio in master.audios)
        ]
        if qualities:
            quality = max(qualities)
            self.quality_box["values"] = [f"{quality}p"]
            self.quality.set(f"{quality}p")
        super()._audio_changed(event)

    def _download_line(self, line):
        if line.startswith("Этап:"):
            self.progress["value"] = 0
            self.status.set("Скачиваем озвучку…")
            return
        if line.startswith("Повторное подключение"):
            self.status.set("Сервер не отвечает. Переподключаемся, скачанное сохранено…")
            return
        match = re.match(r"Озвучка: ([\d.]+) MiB, фрагменты (\d+)/(\d+)", line)
        if match:
            size, done, total = match.groups()
            fraction = int(done) / int(total) if int(total) else 1
            self.progress["value"] = 92 * fraction
            self.status.set(f"Озвучка: {fraction:.0%}  ·  {float(size):.0f} МБ")
        elif line.startswith("Извлекаем"):
            self.progress["value"] = 96
            self.status.set("Извлекаем аудио без потери качества…")
        elif line.startswith("Проверяем"):
            self.progress["value"] = 99
            self.status.set("Проверяем готовый аудиофайл…")
        elif line.startswith(("Ошибка:", "ERROR:")):
            self.last_error = line


def main():
    if os.name == "nt":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / "audio_app.log").open("a", encoding="utf-8", buffering=1) as log:
        if sys.stdout is None:
            sys.stdout = log
        if sys.stderr is None:
            sys.stderr = log
        root = tk.Tk()
        AudioApp(root)
        root.mainloop()


if __name__ == "__main__":
    main()
