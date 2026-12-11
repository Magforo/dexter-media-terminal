"""Exercise the actual widgets without downloading media or requiring a network."""

import json
from pathlib import Path
import tempfile
import threading
import time
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import App, DEFAULT_URL, audio_options
from download_video import Audio, Master, Video


MASTER = Master(
    [Video("v1", 1920, 1072, 1080, "full", 100), Video("v2", 1280, 720, 720, "hd", 50)],
    [Audio("a1", "01. NovaFilm (RUS)", "full", "rus"), Audio("a2", "02. Original", "hd", "eng")],
)


class AppTests(unittest.TestCase):
    def setUp(self):
        self.selection_file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "selection.json"
        self.enterContext(patch.object(App, "SELECTION_FILE", self.selection_file))
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = App(self.root, auto_load=False)
        self.episodes = [
            {"id": 14, "order": 4, "season": {"order": 1}, "episodeVariants": [{}]},
            {"id": 21, "order": 1, "season": {"order": 2}, "episodeVariants": [{}]},
        ]
        self.app.cache = {e["id"]: [({}, MASTER)] for e in self.episodes}
        self.client = SimpleNamespace(page_url=DEFAULT_URL, episodes=self.episodes, content={"title": "Dexter"})
        self.app._catalog_ready(self.client)

    def tearDown(self):
        self.root.update_idletasks()
        self.app.close()

    def test_selection_cascades_and_quality_limits_audio(self):
        self.assertEqual(self.app.episode.get(), "4")
        self.assertEqual(self.app.audio.get(), "NovaFilm (RUS)")
        self.app.season.set("2")
        self.app.change_season()
        self.assertEqual(self.app.episode.get(), "1")
        self.app.quality.set("720p")
        self.app.change_quality()
        self.assertEqual(self.app.audio.get(), "Original")
        self.assertEqual(audio_options([({}, MASTER)], 720), ["Original"])

    def test_reopen_restores_last_selection_without_a_download(self):
        url = "https://example.test/other-show"
        episode = {"id": 22, "order": 2, "season": {"order": 2}, "episodeVariants": [{}]}
        self.episodes.append(episode)
        self.app.cache[22] = [({}, MASTER)]
        self.app.url.set(url)
        self.client.page_url = url
        self.app._catalog_ready(self.client)
        self.app.season.set("2")
        self.app.season_box.event_generate("<<ComboboxSelected>>")
        self.app.episode.set("2")
        self.app.episode_box.event_generate("<<ComboboxSelected>>")
        self.app.quality.set("720p")
        self.app.quality_box.event_generate("<<ComboboxSelected>>")
        self.app.audio_box.event_generate("<<ComboboxSelected>>")
        self.assertEqual(json.loads(self.selection_file.read_text("utf-8")),
                         {"url": url, "season": "2", "episode": "2", "audio": "Original"})

        self.root.update_idletasks()
        self.app.close()
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = App(self.root, auto_load=False)
        self.assertEqual(self.app.url.get(), url)
        early_master = Master([MASTER.videos[0]], [MASTER.audios[0]])
        self.client.masters = lambda *_args, **_kwargs: iter([({}, early_master), ({}, MASTER)])
        with patch("app.Player3", return_value=self.client):
            self.app.load_catalog()
            deadline = time.monotonic() + 2
            while 22 not in self.app.cache and time.monotonic() < deadline:
                self.root.update()
                time.sleep(.01)
        self.assertEqual((self.app.season.get(), self.app.episode.get()), ("2", "2"))
        self.assertEqual((self.app.quality.get(), self.app.audio.get()), ("720p", "Original"))

    def test_incomplete_stream_load_does_not_overwrite_saved_voice(self):
        self.app.audio.set("Многоголосый (RUS)")
        self.app._audio_changed()
        self.app.previous_audio = self.app.audio.get()
        self.app.restoring_audio = True
        self.app._streams_ready((14, [({}, MASTER)]), cache=False)
        self.assertEqual(self.app.audio.get(), "NovaFilm (RUS)")
        self.assertEqual(json.loads(self.selection_file.read_text("utf-8"))["audio"], "Многоголосый (RUS)")

    def test_editing_url_prevents_downloading_old_catalog(self):
        self.app.url.set("https://example.test/another-show")
        self.assertEqual(str(self.app.download_button["state"]), "disabled")
        with patch("app.subprocess.Popen") as launch:
            self.app.download()
            launch.assert_not_called()

    def test_download_failure_does_not_show_success(self):
        self.app.last_error = "Ошибка: CDN недоступен"
        self.app._finished(1)
        self.assertIn("CDN", self.app.status.get())
        self.assertNotEqual(float(self.app.progress["value"]), 100)

    def test_hybrid_progress_and_retry_are_visible(self):
        self.app._download_line('Этап: озвучка из Default')
        self.app._download_line('Озвучка: 100.0 MiB, фрагменты 100/100')
        self.assertEqual(float(self.app.progress['value']), 15)
        self.app._download_line('Этап: видео')
        self.app._download_line('Видео: 500.0 MiB, фрагменты 50/100')
        self.assertEqual(float(self.app.progress['value']), 55)
        self.app._download_line('Повторное подключение к видео; скачанные части сохранены…')
        self.assertIn('Переподключаемся', self.app.status.get())

    def test_delayed_voice_restores_previous_selection_without_changing_quality(self):
        extra = Master([Video('v', 1920, 1072, 1080, 'hybrid', 10)],
                       [Audio('a', 'Многоголосый (RUS)', 'hybrid', 'rus')])
        self.app.previous_audio = 'Многоголосый (RUS)'
        self.app._streams_ready((14, [({}, MASTER)]), cache=False)
        self.app._streams_ready((14, [({}, MASTER), ({'hybrid': True}, extra)]))
        self.assertEqual(self.app.quality.get(), '1080p')
        self.assertEqual(self.app.audio.get(), 'Многоголосый (RUS)')

    def test_slow_extra_source_does_not_block_selection_or_replace_current_episode(self):
        release = threading.Event()
        hybrid = Master([Video('v', 1920, 1072, 1080, 'hybrid', 10)],
                        [Audio('a', 'Многоголосый (RUS)', 'hybrid', 'rus')])
        def masters(episode, quick=False):
            yield {}, MASTER
            release.wait(5)
            yield {'hybrid': True}, hybrid
        self.client.masters = masters
        self.app.cache.clear()
        self.app.season.set('1')
        self.app.episode.set('4')
        try:
            self.app.load_streams()
            deadline = time.monotonic() + 2
            while self.app.busy and time.monotonic() < deadline:
                self.root.update()
                time.sleep(.01)
            self.assertFalse(self.app.busy)
            self.assertEqual(str(self.app.episode_box['state']), 'readonly')
            self.assertEqual(self.app.audio.get(), 'NovaFilm (RUS)')
            self.app.season.set('2')
            self.app.change_season()
            release.set()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                self.root.update()
                if not self.app.busy and 21 in self.app.cache:
                    break
                time.sleep(.01)
            self.assertEqual(self.app.episode.get(), '1')
            self.assertIn('Многоголосый (RUS)', self.app.audio_box['values'])
            self.assertEqual(self.app.selected_episode, 21)
        finally:
            release.set()

    def test_switch_episodes_while_first_request_is_pending(self):
        release = threading.Event()
        self.app.cache.clear()
        self.episodes.append({"id": 15, "order": 5, "season": {"order": 1}, "episodeVariants": [{}]})

        def masters(episode, quick=False):
            if episode["id"] == 14:
                release.wait(4)
            yield {}, MASTER

        self.client.masters = masters
        try:
            self.app.load_streams()
            self.assertTrue(self.app.busy)
            self.assertEqual(str(self.app.episode_box["state"]), "readonly")
            self.app.episode.set("5")
            self.app.load_streams()
            deadline = time.monotonic() + 2
            while 15 not in self.app.cache and time.monotonic() < deadline:
                self.root.update()
                time.sleep(.01)
            self.assertIn(15, self.app.cache)
            self.assertEqual(self.app.episode.get(), "5")
            self.assertFalse(self.app.busy)
        finally:
            release.set()


if __name__ == "__main__":
    unittest.main()
