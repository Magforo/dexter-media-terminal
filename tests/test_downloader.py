import unittest
import json
import re
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests
from download_video import (
    Audio, DownloadError, Master, Video, normalized_audio, parse_master,
    player3_url, safe_name, select_episodes, select_streams, window_value,
    ffmpeg_path, save_episode, Player3, download_track, fetch_default,
)
import yt_dlp


MASTER = '''#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio720",NAME="01. Двухголосый. NovaFilm (RUS)",URI="/720/audio.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio1080",NAME="01. Двухголосый. NovaFilm (RUS)",URI="/1080/audio.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio1080",NAME="07. Двухголосый. NovaFilm (RUS) AC3",URI="/1080/ac3.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio1080",NAME="03. Многоголосый. Fox Crime (RUS)",URI="/1080/fox.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=2200000,RESOLUTION=1280x714,CODECS="avc1.640028,mp4a.40.2",AUDIO="audio720"
/720/video.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=6500000,RESOLUTION=1920x1072,CODECS="avc1.640028,mp4a.40.2",AUDIO="audio1080"
/1080/video.m3u8
#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH=800000,URI="/1080/iframes.m3u8",RESOLUTION=1920x1072
'''


class PlayerSelectionTests(unittest.TestCase):
    def test_player3_is_selected_independently_of_dom_order(self):
        html = '''<span data-src="//wrong.test/1" data-provider="0"></span>
        <span data-provider="3" class="current" data-src="//right.test/iframe?a=1&amp;b=2"></span>
        <iframe src="https://wrong.test/1"></iframe>'''
        self.assertEqual(player3_url(html, "https://example.test/series"),
                         "https://right.test/iframe?a=1&b=2")

    def test_missing_player3_never_falls_back(self):
        with self.assertRaises(DownloadError):
            player3_url('<iframe src="https://wrong.test/1"></iframe>', "https://example.test")

    def test_bootstrap_is_parsed_as_data(self):
        html = "window.MOVIE_ID=2330;window.REQUEST_HEADERS={'Token':'example'};"
        self.assertEqual(window_value(html, "MOVIE_ID"), 2330)
        self.assertEqual(window_value(html, "REQUEST_HEADERS"), {"Token": "example"})
        with self.assertRaises(DownloadError):
            window_value("window.MOVIE_ID=alert(1);", "MOVIE_ID")

    def test_loopback_dns_falls_back_for_the_page_only(self):
        url = "https://uakinogo.is/1629-dekster.html"
        client = object.__new__(Player3)
        with requests.Session() as client.session:
            client.session.trust_env = False
            original_adapter = client.session.get_adapter("https://player.test/")
            attempts = []

            def get_page(request_url):
                self.assertEqual(request_url, url)
                self.assertIs(client.session.get_adapter("https://player.test/"), original_adapter)
                adapter = client.session.get_adapter(request_url)
                request = requests.Request("GET", request_url).prepare()
                host, tls = adapter.build_connection_pool_key_attributes(request, True)
                attempts.append(host["host"])
                self.assertEqual(tls["server_hostname"], "uakinogo.is")
                self.assertEqual(tls["assert_hostname"], "uakinogo.is")
                if len(attempts) == 1:
                    raise DownloadError("Connection refused") from requests.ConnectionError()
                return "page"

            with patch("download_video.resolves_to_loopback", return_value=True), \
                 patch("download_video.public_page_addresses", return_value=["1.1.1.1", "1.0.0.1"]), \
                 patch.object(client, "get", side_effect=get_page):
                self.assertEqual(client.get_page(url), "page")
            self.assertEqual(attempts, ["1.1.1.1", "1.0.0.1"])

    def test_public_system_address_uses_normal_connection(self):
        url = "https://uakinogo.is/1629-dekster.html"
        client = object.__new__(Player3)
        with requests.Session() as client.session:
            client.session.trust_env = False
            with patch("download_video.resolves_to_loopback", return_value=False), \
                 patch("download_video.public_page_addresses") as lookup, \
                 patch.object(client, "get", return_value="page") as normal_get:
                self.assertEqual(client.get_page(url), "page")
            normal_get.assert_called_once_with(url)
            lookup.assert_not_called()


class StreamSelectionTests(unittest.TestCase):
    def setUp(self):
        # Relative URLs must use the final CDN URL after redirects, not the player host.
        self.master = parse_master(MASTER, "https://cdn.test/redirected/master.m3u8")

    def test_cropped_full_hd_retains_player_label(self):
        video, audio = select_streams(self.master, 1080, "Двухголосый. NovaFilm(RUS)")
        self.assertEqual((video.width, video.height, video.quality), (1920, 1072, 1080))
        self.assertEqual(video.url, "https://cdn.test/1080/video.m3u8")
        self.assertEqual(audio.url, "https://cdn.test/1080/audio.m3u8")
        self.assertEqual(len(self.master.videos), 2)  # I-frame previews are not episodes.

    def test_audio_is_from_selected_quality_group(self):
        _, audio = select_streams(self.master, 720, "Двухголосый. NovaFilm (RUS)")
        self.assertEqual(audio.url, "https://cdn.test/720/audio.m3u8")

    def test_no_silent_quality_downgrade(self):
        with self.assertRaises(DownloadError):
            select_streams(self.master, 2160, "Двухголосый. NovaFilm (RUS)")

    def test_no_silent_voice_replacement(self):
        with self.assertRaises(DownloadError):
            select_streams(self.master, 1080, "LostFilm")

    def test_ambiguous_short_voice_name_is_rejected(self):
        with self.assertRaisesRegex(DownloadError, "неоднозначно"):
            select_streams(self.master, 1080, "NovaFilm")

    def test_exact_voice_beats_ac3_variant(self):
        _, audio = select_streams(self.master, 1080, "Двухголосый NovaFilm RUS")
        self.assertNotIn("AC3", audio.name)

    def test_actual_height_used_without_player_label(self):
        master = parse_master(MASTER.replace("audio1080", "main"), "https://cdn.test/master.m3u8")
        self.assertEqual(master.videos[1].quality, 1072)

    def test_audio_from_another_group_is_not_used(self):
        master = Master([Video("v", 1920, 1080, 1080, "video-audio", 1)],
                        [Audio("a", "NovaFilm", "another-audio", "rus")])
        with self.assertRaises(DownloadError):
            select_streams(master, 1080, "NovaFilm")

    def test_menu_includes_default_without_waiting_for_slow_mp4(self):
        class Response:
            url = 'https://cdn.test/master.m3u8'
            headers = {'Content-Type': 'application/vnd.apple.mpegurl'}
            def __enter__(self): return self
            def __exit__(self, *args): pass
            class Raw:
                def read(self, size, decode_content=True):
                    return MASTER.encode('utf-8')
            raw = Raw()
        client = object.__new__(Player3)
        client.media_headers = {}
        def get(url, **kwargs):
            self.assertEqual(url, 'https://cdn.test/hls')
            return Response()
        client.get = get
        episode = {'episodeVariants': [
            {'title': 'Оригинал', 'filepath': 'https://cdn.test/hls'},
            {'title': 'Default', 'filepath': 'https://cdn.test/slow.mp4'},
        ]}
        masters = list(client.masters(episode, quick=True))
        choices = [(v.quality, a.name) for _, m in masters for v in m.videos
                   for a in m.audios if a.group == v.audio_group]
        self.assertIn((1080, 'Многоголосый (RUS)'), choices)


class EpisodeSelectionTests(unittest.TestCase):
    def setUp(self):
        self.episodes = [{"id": season * 100 + ep, "season": {"order": season}, "order": ep}
                         for season in (1, 2) for ep in (1, 2, 3, 4)]

    def test_exact_season_and_episode(self):
        self.assertEqual(select_episodes(self.episodes, 1, "4")[0]["id"], 104)

    def test_ranges_and_duplicates(self):
        result = select_episodes(self.episodes, 2, "1-3,2,4")
        self.assertEqual([e["id"] for e in result], [201, 202, 203, 204])

    def test_all(self):
        self.assertEqual(len(select_episodes(self.episodes, 1, "all")), 4)

    def test_missing_episode_or_invalid_range_fails_before_download(self):
        for spec in ("1,5", "4-1", "0", "wrong", "1-1000000"):
            with self.subTest(spec=spec), self.assertRaises(DownloadError):
                select_episodes(self.episodes, 1, spec)

    def test_safe_filename(self):
        self.assertEqual(safe_name('Example: show / season'), 'Example_ show _ season')
        self.assertEqual(normalized_audio('01. NovaFilm (RUS)'), 'novafilmrus')


class HybridDownloadTests(unittest.TestCase):
    @staticmethod
    def first_audio_timestamp(ffmpeg, path):
        output = subprocess.check_output([ffmpeg, '-v', 'error', '-i', str(path), '-map', '0:a:0',
                                          '-c', 'copy', '-f', 'framecrc', '-'], text=True)
        tb = re.search(r'#tb 0: (\d+)/(\d+)', output)
        row = next(line for line in output.splitlines() if line and not line.startswith('#'))
        return int(row.split(',')[2]) * int(tb[1]) / int(tb[2])

    def test_combines_different_duration_sources_and_delays_audio(self):
        ffmpeg = ffmpeg_path()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            original = root / 'source.mp4'
            video_path = root / 'video.ts'
            subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=192x108:r=25',
                            '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '2',
                            '-c:v', 'libx264', '-c:a', 'aac', str(original)], check=True)
            subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=192x108:r=25',
                            '-t', '9', '-c:v', 'libx264', str(video_path)], check=True)
            baseline = root / 'baseline.mp4'
            subprocess.run([ffmpeg, '-v', 'error', '-i', str(video_path), '-i', str(original),
                            '-map', '0:v:0', '-map', '1:a:0', '-c', 'copy', str(baseline)], check=True)
            class Response:
                status_code = 200
                headers = {'Content-Length': str(original.stat().st_size)}
                def __enter__(self): return self
                def __exit__(self, *args): pass
                def iter_content(self, size):
                    yield original.read_bytes()
            client = SimpleNamespace(page_url='https://example.test', movie_id=1,
                                     content={'slug': 'show'}, media_headers={}, get=lambda *a, **k: Response())
            episode = {'id': 14, 'order': 1, 'season': {'order': 4}}
            direct = Video('https://cdn.test/file', 192, 108, 108, 'direct', 0)
            video = Video('https://cdn.test/video', 192, 108, 1080, 'hybrid', 1)
            audio = Audio('https://cdn.test/file', 'Многоголосый (RUS)', 'hybrid', 'rus')
            variant = {'id': 99, 'hybrid': True, 'direct_video': direct, 'direct_duration': 2.0}
            def copy_video(url, path, *args):
                path.write_bytes(video_path.read_bytes())
            with patch('download_video.playlist_duration', return_value=9.0), patch('download_video.download_track', side_effect=copy_video), patch('sync_match.find_audio_offset', return_value=2.1):
                result = save_episode(client, episode, variant, video, audio, root / 'out', 1)
            self.assertTrue(result.exists())

            self.assertIn('1080p', result.name)
            offset = self.first_audio_timestamp(ffmpeg, result) - self.first_audio_timestamp(ffmpeg, baseline)
            self.assertAlmostEqual(offset, 2.1, delta=0.05)

            report = json.loads(result.with_suffix('.json').read_text('utf-8'))
            self.assertEqual(report['audio_delay_seconds'], 2.1)

            # An older result is corrected as a separate copy instead of being re-downloaded.
            result.write_bytes(baseline.read_bytes())
            report.pop('audio_delay_seconds')
            report.pop('sync_method')
            result.with_suffix('.json').write_text(json.dumps(report), 'utf-8')
            with patch('download_video.playlist_duration', return_value=9.0), patch('download_video.download_track', side_effect=AssertionError('unexpected download')), patch('sync_match.find_audio_offset', return_value=2.1):
                corrected = save_episode(client, episode, variant, video, audio, root / 'out', 1)
            self.assertNotEqual(corrected, result)
            self.assertEqual(result.read_bytes(), baseline.read_bytes())
            offset = self.first_audio_timestamp(ffmpeg, corrected) - self.first_audio_timestamp(ffmpeg, baseline)
            self.assertAlmostEqual(offset, 2.1, delta=0.05)
    def test_lazy_default_is_downloaded_then_probed_locally(self):
        ffmpeg = ffmpeg_path()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source.mp4'
            video_path = root / 'video.ts'
            subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=192x108:r=25',
                            '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '3', '-c:v', 'libx264',
                            '-c:a', 'aac', str(source)], check=True)
            subprocess.run([ffmpeg, '-v', 'error', '-i', str(source), '-map', '0:v', '-c', 'copy', str(video_path)], check=True)
            class Response:
                status_code = 200
                headers = {'Content-Type': 'video/mp4', 'Content-Length': str(source.stat().st_size)}
                def __enter__(self): return self
                def __exit__(self, *args): pass
                def iter_content(self, size): yield source.read_bytes()
            client = SimpleNamespace(page_url='https://example.test', movie_id=1,
                                     content={'slug': 'show'}, media_headers={}, get=lambda *a, **k: Response())
            episode = {'id': 14, 'order': 1, 'season': {'order': 4}}
            video = Video('https://cdn.test/video', 192, 108, 1080, 'hybrid', 1)
            audio = Audio('https://cdn.test/file', 'Многоголосый (RUS)', 'hybrid', 'rus')
            variant = {'id': 99, 'hybrid': True, 'lazy_default': True}
            def copy_video(url, path, *args): path.write_bytes(video_path.read_bytes())
            with patch('download_video.playlist_duration', return_value=3.0), patch('download_video.download_track', side_effect=copy_video), patch('sync_match.find_audio_offset', return_value=0):
                result = save_episode(client, episode, variant, video, audio, root / 'out', 1)
            self.assertTrue(result.exists())



class RetryTests(unittest.TestCase):
    def test_default_uses_resolved_cdn_to_resume_after_interrupted_response(self):
        player_url = "https://player.test/default"
        cdn_url = "https://cdn.test/source"
        requests_seen = []

        class Response:
            url = cdn_url

            def __init__(self, resumed):
                self.status_code = 206 if resumed else 200
                self.headers = {"Content-Type": "video/mp4", "Content-Length": "3" if resumed else "6"}
                if resumed:
                    self.headers["Content-Range"] = "bytes 3-5/6"

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def iter_content(self, size):
                if self.status_code == 200:
                    yield b"abc"
                    raise requests.ConnectionError("Disconnected")
                yield b"def"

        def get(url, headers, stream):
            requests_seen.append((url, headers.get("Range")))
            return Response(url == cdn_url)

        client = SimpleNamespace(media_headers={}, get=get)
        with tempfile.TemporaryDirectory() as folder, patch("download_video.time.sleep"):
            result = fetch_default(client, player_url, Path(folder))
            self.assertEqual(result.read_bytes(), b"abcdef")
        self.assertEqual(requests_seen, [(player_url, None), (cdn_url, "bytes=3-")])

    def test_default_http_410_refreshes_link_and_continues_partial_file(self):
        requests_seen = []
        class Response:
            status_code = 206
            headers = {'Content-Type': 'video/mp4', 'Content-Range': 'bytes 3-5/6', 'Content-Length': '3'}
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def iter_content(self, size): yield b'def'
        def get(url, headers, stream):
            requests_seen.append((url, headers.get('Range')))
            if len(requests_seen) == 1:
                raise DownloadError('Не удалось получить данные: HTTP 410.')
            return Response()
        client = SimpleNamespace(media_headers={}, get=get)
        with tempfile.TemporaryDirectory() as folder, patch('download_video.time.sleep'):
            work = Path(folder)
            (work / 'default_source.mp4.part').write_bytes(b'abc')
            result = fetch_default(client, 'https://old.test/file', work,
                                   refresh=lambda: ('https://new.test/file', {}))
            self.assertEqual(result.read_bytes(), b'abcdef')
        self.assertEqual(requests_seen, [('https://old.test/file', 'bytes=3-'),
                                         ('https://new.test/file', 'bytes=3-')])

    def test_default_preserves_partial_when_server_ignores_the_range(self):
        class Response:
            status_code = 200
            headers = {"Content-Type": "video/mp4", "Content-Length": "6"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def iter_content(self, size):
                raise AssertionError("The existing partial file must be kept.")

        client = SimpleNamespace(media_headers={}, get=lambda *args, **kwargs: Response())
        with tempfile.TemporaryDirectory() as folder, patch("download_video.time.sleep"):
            partial = Path(folder) / "default_source.mp4.part"
            partial.write_bytes(b"abc")
            with self.assertRaisesRegex(DownloadError, "Скачанные части сохранены"):
                fetch_default(client, "https://example.test/file", Path(folder))
            self.assertEqual(partial.read_bytes(), b"abc")

    def test_timeout_refreshes_url_and_keeps_resume_enabled(self):
        attempts = []
        class FakeDownloader:
            def __init__(self, options):
                self.options = options.copy()
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def process_ie_result(self, info, download):
                attempts.append((info['url'], self.options['continuedl']))
                if len(attempts) == 1:
                    raise yt_dlp.utils.DownloadError('Read timed out')
        with tempfile.TemporaryDirectory() as folder, patch('yt_dlp.YoutubeDL', FakeDownloader), patch('download_video.time.sleep'):
            download_track('https://old.test/video', Path(folder) / 'video.ts', {}, 2, 'Видео',
                           refresh=lambda: ('https://new.test/video', {'Referer': 'https://test/'}))
        self.assertEqual(attempts, [('https://old.test/video', True), ('https://new.test/video', True)])


if __name__ == "__main__":
    unittest.main()
