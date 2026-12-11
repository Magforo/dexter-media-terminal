"""Create a copy of a video with its audio shifted, without re-downloading."""
import math
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from download_video import PROCESS_FLAGS, ROOT, ffmpeg_path


def shifted_copy(source: Path, delay: float, target: Path | None = None) -> Path:
    if not math.isfinite(delay) or not -30 <= delay <= 30:
        raise ValueError("Укажите сдвиг от −30 до 30 секунд.")
    if not source.is_file():
        raise ValueError("Выберите существующий видеофайл.")
    target = target or source.with_name(f"{source.stem}_sync_{delay:+g}s{source.suffix}")
    if target.exists():
        raise ValueError(f"Файл уже существует: {target.name}")
    partial = target.with_name(target.stem + ".part" + target.suffix)
    if partial.exists():
        raise ValueError(f"Временный файл уже существует: {partial.name}")
    command = [ffmpeg_path(), '-nostdin', '-hide_banner', '-v', 'error', '-n',
               '-i', str(source), '-itsoffset', str(delay), '-i', str(source),
               '-map', '0:v', '-map', '1:a', '-map', '0:s?', '-map_metadata', '0',
               '-c', 'copy', str(partial)]
    try:
        result = subprocess.run(command, capture_output=True, encoding='utf-8', errors='replace',
                                creationflags=PROCESS_FLAGS)
        if result.returncode:
            raise RuntimeError("Не удалось сохранить видео: " + result.stderr[-1000:])
        partial.rename(target)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    return target


def build_window(root):
    root.title('Синхронизация звука')
    root.geometry('560x280')
    root.resizable(False, False)
    root.option_add('*Font', '{Segoe UI} 10')
    frame = ttk.Frame(root, padding=20)
    frame.pack(fill='both', expand=True)
    frame.columnconfigure(0, weight=1)
    selected = tk.StringVar()
    delay = tk.StringVar(value='2.5')
    status = tk.StringVar(value='Выберите скачанную серию.')
    ttk.Label(frame, text='Скачанный видеофайл').grid(row=0, column=0, sticky='w')
    ttk.Entry(frame, textvariable=selected).grid(row=1, column=0, sticky='ew', pady=(5, 15), padx=(0, 8))
    def choose():
        path = filedialog.askopenfilename(parent=root, initialdir=ROOT / 'downloads',
                                          filetypes=[('Видео', '*.mp4 *.mkv *.mov'), ('Все файлы', '*.*')])
        if path:
            selected.set(path)
    ttk.Button(frame, text='Выбрать…', command=choose).grid(row=1, column=1, sticky='n')
    ttk.Label(frame, text='Задержать звук на (секунды)').grid(row=2, column=0, sticky='w')
    ttk.Entry(frame, textvariable=delay, width=10).grid(row=3, column=0, sticky='w', pady=(5, 8))
    ttk.Label(frame, text='Если звук спешит — укажите положительное число.', foreground='#66757b').grid(row=4, column=0, columnspan=2, sticky='w')
    def start():
        try:
            seconds = float(delay.get().replace(',', '.'))
            if not math.isfinite(seconds) or not -30 <= seconds <= 30:
                raise ValueError('Укажите сдвиг от −30 до 30 секунд.')
            source = Path(selected.get())
            if not selected.get() or not source.is_file():
                raise ValueError('Выберите существующий видеофайл.')
        except ValueError as exc:
            messagebox.showerror('Проверьте данные', str(exc), parent=root)
            return
        button.configure(state='disabled')
        status.set('Создаём копию с исправленным звуком…')
        def work():
            try:
                result = shifted_copy(source, seconds)
                root.after(0, lambda: finished(f'Готово: {result.name}'))
            except Exception as exc:
                message = str(exc)
                root.after(0, lambda: finished('Ошибка: ' + message))
        threading.Thread(target=work, daemon=True).start()
    def finished(message):
        status.set(message)
        button.configure(state='normal')
    button = ttk.Button(frame, text='Создать исправленную копию', command=start)
    button.grid(row=5, column=0, columnspan=2, sticky='ew', pady=(18, 8))
    ttk.Label(frame, textvariable=status, wraplength=500).grid(row=6, column=0, columnspan=2, sticky='w')


def main():
    root = tk.Tk()
    build_window(root)
    root.mainloop()


if __name__ == '__main__':
    main()
