import io
import json
import subprocess
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from audio_app import AudioApp
from download_audio import audio_extension, inspect_audio, save_audio
from download_video import Audio, Master, Video, ffmpeg_path


class AudioDownloadTests(unittest.TestCase):
    def test_extracts_default_audio_without_video_or_reencoding(self):
        ffmpeg = ffmpeg_path()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.mp4"
            subprocess.run([
                ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=blue:s=192x108:r=25",
                "-f", "lavfi", "-i", "sine=frequency=440", "-t", "2",
                "-c:v", "libx264", "-c:a", "aac", str(source),
            ], check=True)

            class Response:
                status_code = 200
                headers = {"Content-Type": "video/mp4", "Content-Length": str(source.stat().st_size)}

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

                def iter_content(self, size):
                    yield source.read_bytes()

            client = SimpleNamespace(
                page_url="https://example.test/show", movie_id=1, content={"slug": "show"},
                media_headers={}, get=lambda *args, **kwargs: Response(),
            )
            episode = {"id": 14, "order": 1, "season": {"order": 4}}
            variant = {"id": 99, "hybrid": True, "lazy_default": True}
            video = Video("https://cdn.test/video", 1920, 1080, 1080, "hybrid", 1)
            audio = Audio("https://cdn.test/default", "Многоголосый (RUS)", "hybrid", "rus")
            result = save_audio(client, episode, variant, video, audio, root / "out", 1)

            self.assertEqual(result.suffix, ".m4a")
            codec, duration, video_count = inspect_audio(ffmpeg, result)
            self.assertEqual(codec, "aac")
            self.assertAlmostEqual(duration, 2, delta=.1)
            self.assertEqual(video_count, 0)
            report = json.loads(result.with_suffix(".json").read_text("utf-8"))
            self.assertEqual(report["audio"], "Многоголосый (RUS)")
            self.assertEqual(report["verification"]["video_streams"], 0)

    def test_uses_matroska_for_ac3(self):
        self.assertEqual(audio_extension("ac3"), ".mka")


class AudioAppTests(unittest.TestCase):
    def setUp(self):
        self.selection_file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "selection.json"
        self.enterContext(patch.object(AudioApp, "SELECTION_FILE", self.selection_file))
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = AudioApp(self.root, auto_load=False)

    def tearDown(self):
        self.app.close()

    def test_launches_separate_audio_downloader(self):
        self.app.client = object()
        self.app.loaded_url = self.app.url.get()
        self.app.season.set("5")
        self.app.episode.set("8")
        self.app.quality.set("1080p")
        self.app.audio.set("Многоголосый (RUS)")
        with patch("app.subprocess.Popen") as launch:
            process = launch.return_value
            process.stdout = io.StringIO("")
            process.wait.return_value = 0
            self.app.download()
            command = launch.call_args.args[0]
        self.assertIn("download_audio.py", command[1])
        self.assertIn("audio_downloads", command[-1])
        saved = json.loads(self.selection_file.read_text("utf-8"))
        self.assertEqual((saved["season"], saved["episode"], saved["audio"]),
                         ("5", "8", "Многоголосый (RUS)"))

    def test_quality_control_is_hidden(self):
        self.assertFalse(self.app.quality_box.grid_info())

    def test_lists_tracks_from_all_quality_groups(self):
        masters = [({}, Master(
            [Video("v1080", 1920, 1080, 1080, "high", 2),
             Video("v720", 1280, 720, 720, "low", 1)],
            [Audio("a1", "NovaFilm (RUS)", "high", "rus"),
             Audio("a2", "Original (ENG)", "low", "eng")],
        ))]
        self.app._streams_ready((1, masters))
        self.assertEqual(tuple(self.app.audio_box["values"]), ("NovaFilm (RUS)", "Original (ENG)"))
        self.app.audio.set("Original (ENG)")
        self.app._audio_changed()
        self.assertEqual(self.app.quality.get(), "720p")


if __name__ == "__main__":
    unittest.main()
