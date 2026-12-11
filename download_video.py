"""Download episodes from uakinogo's Player 3, selecting its HLS audio track."""

from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from ipaddress import IPv4Address, ip_address
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
from urllib.parse import urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter
from requests.utils import select_proxy
from urllib3.util.retry import Retry


BUNDLED = getattr(sys, "frozen", False)
ROOT = (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "DexterMediaTerminal"
        if BUNDLED else Path(__file__).resolve().parent)
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0 Safari/537.36"
PROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


class DownloadError(Exception):
    """An actionable download or selection error."""


class PlayerLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("data-provider") == "3" and attrs.get("data-src"):
            self.links.append(attrs["data-src"])


def player3_url(html: str, page_url: str) -> str:
    parser = PlayerLinks()
    parser.feed(html)
    if not parser.links:
        raise DownloadError('На странице не найден «Плеер 3» (data-provider="3").')
    return urljoin(page_url, parser.links[0])


def window_value(html: str, name: str):
    match = re.search(r"window\." + re.escape(name) + r"\s*=\s*(\{.*?\}|'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|\d+)\s*;", html, re.S)
    if not match:
        raise DownloadError(f"Плеер 3 изменился: отсутствует {name}.")
    try:
        return ast.literal_eval(match[1])
    except (ValueError, SyntaxError) as exc:
        raise DownloadError(f"Не удалось прочитать {name} из Плеера 3.") from exc


def resolves_to_loopback(host: str) -> bool:
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False
    return bool(addresses) and all(ip_address(entry[4][0]).is_loopback for entry in addresses)


def public_page_addresses(host: str) -> list[str]:
    for resolver in ("https://cloudflare-dns.com/dns-query", "https://dns.google/resolve"):
        try:
            response = requests.get(resolver, params={"name": host, "type": "A"},
                                    headers={"Accept": "application/dns-json"}, timeout=(4, 4))
            response.raise_for_status()
            records = response.json().get("Answer", [])
            addresses = [IPv4Address(record["data"]) for record in records if record.get("type") == 1]
        except (requests.RequestException, ValueError, AttributeError, KeyError, TypeError):
            continue
        public = [str(address) for address in addresses if address.is_global and not address.is_multicast]
        if public:
            return list(dict.fromkeys(public))
    return []


class ResolvedHTTPSAdapter(HTTPAdapter):
    """Connect to a resolved address while retaining the request's Host and TLS identity."""

    def __init__(self, address: str):
        super().__init__()
        self.address = address

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        host_params, pool_kwargs = super().build_connection_pool_key_attributes(request, verify, cert)
        hostname = host_params["host"]
        host_params["host"] = self.address
        pool_kwargs.update(server_hostname=hostname, assert_hostname=hostname)
        return host_params, pool_kwargs

    def send(self, request, **kwargs):
        routed = request.copy()
        routed.headers["Host"] = urlsplit(request.url).netloc
        response = super().send(routed, **kwargs)
        response.request = request
        return response


class Player3:
    def __init__(self, page_url: str):
        self.page_url = page_url
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        retry = Retry(total=4, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504))
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        self.stream_session = requests.Session()
        self.stream_session.headers["User-Agent"] = USER_AGENT
        page = self.get_page(page_url)
        iframe = self.get(player3_url(page.text, page.url), headers={"Referer": page.url})
        html = iframe.content.decode("utf-8-sig")
        self.iframe_url = iframe.url
        self.base = window_value(html, "ENV_BASE_URL").rstrip("/") + "/catalog-api"
        self.movie_id = int(window_value(html, "MOVIE_ID"))
        origin = urlsplit(page.url)
        self.api_headers = {
            **window_value(html, "REQUEST_HEADERS"),
            "Referer": iframe.url,
            "X-Ancestor-Origin": f"{origin.scheme}://{origin.netloc}",
            "X-Parent-Referrer": page.url,
            "X-Has-Token": "true",
            "CDC-FRIENDLY": "false",
        }
        # The public API headers belong only to the catalog, never to CDN hosts.
        self.media_headers = {"User-Agent": USER_AGENT, "Referer": iframe.url}
        self.content = self.api(f"/contents/{self.movie_id}")
        self.episodes = self.api(f"/episodes?content-id={self.movie_id}")
        if not isinstance(self.episodes, list):
            raise DownloadError("Плеер вернул неизвестный формат каталога серий.")

    def get_page(self, url):
        origin = urlsplit(url)
        if origin.scheme != "https" or origin.netloc.lower() not in ("uakinogo.is", "uakinogo.is:443"):
            return self.get(url)
        proxies = self.session.merge_environment_settings(url, {}, None, None, None)["proxies"]
        if select_proxy(url, proxies) or not resolves_to_loopback(origin.hostname):
            return self.get(url)

        prefix = f"https://{origin.netloc.lower()}/"
        for address in public_page_addresses(origin.hostname):
            adapter = ResolvedHTTPSAdapter(address)
            self.session.mount(prefix, adapter)
            try:
                return self.get(url)
            except DownloadError as exc:
                del self.session.adapters[prefix]
                adapter.close()
                if not isinstance(exc.__cause__, requests.ConnectionError):
                    raise
        raise DownloadError("Системный DNS возвращает локальный адрес для uakinogo.is. "
                            "Через резервный DNS сайт тоже не открылся. Попробуйте ещё раз позже.")

    def get(self, url, **kwargs):
        if urlsplit(url).scheme not in ("https", "http"):
            raise DownloadError("Поддерживаются только HTTP(S)-адреса.")
        try:
            streaming = kwargs.get("stream", False)
            session = self.stream_session if streaming else self.session
            response = session.get(url, timeout=(8, 15) if streaming else (15, 45), **kwargs)
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            # Signed paths and query strings should not end up in logs.
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if exc.response is not None:
                exc.response.close()
            raise DownloadError(f"Не удалось получить данные с {urlsplit(url).hostname}: "
                                f"{('HTTP ' + str(status)) if status else type(exc).__name__}.") from exc

    def api(self, path):
        try:
            return self.get(self.base + path, headers=self.api_headers).json()
        except ValueError as exc:
            raise DownloadError("Каталог вернул ответ, который не является JSON.") from exc

    def masters(self, episode, quick=False):
        failures = []
        hls_videos = []
        source_ids = {}
        defaults = [v for v in episode.get("episodeVariants", [])
                    if v.get("title", "").casefold() == "default" and v.get("filepath")]
        for variant in sorted(episode.get("episodeVariants", []),
                              key=lambda v: v.get("title", "").casefold() == "default"):
            url = variant.get("filepath")
            if not url:
                continue
            # The catalog identifies Default; its slow MP4 probe is only needed on download.
            if variant.get("title", "").casefold() == "default" and (quick or hls_videos):
                continue
            try:
                # Some variants are large direct MP4 files. Never read these just to list options.
                with self.get(url, headers=self.media_headers, stream=True) as response:
                    content_type = response.headers.get("Content-Type", "").lower()
                    if content_type.startswith(("video/", "audio/")) and "mpegurl" not in content_type:
                        if variant.get("title", "").casefold() == "default" and content_type.startswith("video/mp4"):
                            direct = probe_direct(response.url, self.media_headers)
                            if direct:
                                video, duration = direct
                                variant = {**variant, "direct_duration": duration}
                                yield variant, Master([video], [Audio(response.url, "Многоголосый (RUS)", "direct", "rus")])
                                for source in hls_videos:
                                    if source.quality <= video.quality:
                                        continue
                                    hybrid = Video(source.url, source.width, source.height, source.quality,
                                                   "hybrid", source.bandwidth)
                                    yield {**variant, "hybrid": True, "direct_video": video,
                                           "source_variant_id": source_ids.get(source)}, Master(
                                        [hybrid], [Audio(response.url, "Многоголосый (RUS)", "hybrid", "rus")])
                        continue
                    raw = response.raw.read(2 * 1024 * 1024 + 1, decode_content=True)
                    if len(raw) > 2 * 1024 * 1024:
                        continue
                    text = raw.decode("utf-8-sig")
                    if text.startswith("#EXTM3U"):
                        master = parse_master(text, response.url)
                        hls_videos.extend(master.videos)
                        source_ids.update({video: variant.get('id') for video in master.videos})
                        yield variant, master
            except (DownloadError, UnicodeError, requests.RequestException, subprocess.TimeoutExpired) as exc:
                failures.append(str(exc))
        if defaults and hls_videos:
            variant = defaults[0]
            for source in hls_videos:
                hybrid = Video(source.url, source.width, source.height, source.quality, "hybrid", source.bandwidth)
                yield {**variant, "hybrid": True, "lazy_default": True,
                       "source_variant_id": source_ids.get(source)}, Master(
                    [hybrid], [Audio(variant["filepath"], "Многоголосый (RUS)", "hybrid", "rus")])
        if failures:
            print("Не удалось прочитать часть вариантов: " + "; ".join(failures), file=sys.stderr)


@dataclass(frozen=True)
class Video:
    url: str
    width: int
    height: int
    quality: int
    audio_group: str
    bandwidth: int


@dataclass(frozen=True)
class Audio:
    url: str
    name: str
    group: str
    language: str


@dataclass
class Master:
    videos: list[Video]
    audios: list[Audio]


def probe_direct(url, headers):
    command = [ffmpeg_path(), "-hide_banner"]
    if headers:
        command += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
    result = subprocess.run(command + ["-i", str(url)],
                            capture_output=True, encoding="utf-8", errors="replace",
                            creationflags=PROCESS_FLAGS, timeout=45)
    details = result.stderr
    dimensions = re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b", details)
    duration = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", details)
    if not dimensions or not duration or not re.search(r"Stream #\d+:\d+.*?: Audio:", details):
        return None
    width, height = map(int, dimensions.groups())
    h, m, s = map(float, duration.groups())
    quality = 480 if width == 720 and 400 <= height <= 480 else height
    return Video(url, width, height, quality, "direct", 0), h * 3600 + m * 60 + s


def attributes(line: str) -> dict[str, str]:
    return {m[1]: m[2] if m[2] is not None else m[3]
            for m in re.finditer(r'([A-Z0-9-]+)=(?:"([^"]*)"|([^,]*))', line)}


def parse_master(text: str, base_url: str) -> Master:
    videos, audios = [], []
    pending = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-MEDIA:"):
            attrs = attributes(line)
            if attrs.get("TYPE") == "AUDIO" and attrs.get("URI"):
                audios.append(Audio(urljoin(base_url, attrs["URI"]), attrs.get("NAME", ""),
                                    attrs.get("GROUP-ID", ""), attrs.get("LANGUAGE", "")))
        elif line.startswith("#EXT-X-STREAM-INF:"):
            pending = attributes(line)
        elif line and not line.startswith("#") and pending is not None:
            resolution = re.fullmatch(r"(\d+)x(\d+)", pending.get("RESOLUTION", ""))
            if resolution:
                width, height = map(int, resolution.groups())
                group = pending.get("AUDIO", "")
                label = re.fullmatch(r"audio(\d+)", group, re.I)
                # Player 3 labels cropped 1920x1072 streams as audio1080 / 1080p.
                quality = int(label[1]) if label else height
                videos.append(Video(urljoin(base_url, line), width, height, quality,
                                    group, int(pending.get("BANDWIDTH", 0))))
            pending = None
    return Master(videos, audios)


def normalized_audio(name: str) -> str:
    name = re.sub(r"^\s*\d+[.)]\s*", "", name)
    return re.sub(r"[^\w]+", "", name.casefold())


def select_streams(master: Master, quality: int, requested_audio: str) -> tuple[Video, Audio]:
    videos = sorted((v for v in master.videos if v.quality == quality),
                    key=lambda v: v.bandwidth, reverse=True)
    wanted = normalized_audio(requested_audio)
    for video in videos:
        tracks = [a for a in master.audios if a.group == video.audio_group]
        exact = [a for a in tracks if normalized_audio(a.name) == wanted]
        matches = exact or [a for a in tracks if wanted in normalized_audio(a.name)]
        if len(matches) == 1:
            return video, matches[0]
        if len(matches) > 1:
            raise DownloadError("Название озвучки неоднозначно. Уточните --audio: "
                                + "; ".join(a.name for a in matches))
    qualities = ", ".join(f"{q}p" for q in sorted({v.quality for v in master.videos}))
    names = "; ".join(dict.fromkeys(a.name for a in master.audios))
    raise DownloadError(f"Нет сочетания {quality}p и «{requested_audio}». "
                        f"Качества: {qualities or 'нет'}. Озвучки: {names or 'нет'}.")


def select_episodes(episodes: list[dict], season: int, spec: str) -> list[dict]:
    available = {int(e["order"]): e for e in episodes if int(e["season"]["order"]) == season}
    if not available:
        raise DownloadError(f"Сезон {season} не найден.")
    if spec.lower() == "all":
        numbers = sorted(available)
    else:
        numbers = set()
        for item in spec.split(","):
            match = re.fullmatch(r"\s*(\d+)(?:-(\d+))?\s*", item)
            if not match:
                raise DownloadError("--episode: укажите 4, 1-4, 1,3,5 или all.")
            start, end = int(match[1]), int(match[2] or match[1])
            if start < 1 or end < start or end - start > 10000:
                raise DownloadError("Некорректный диапазон серий.")
            numbers.update(range(start, end + 1))
        numbers = sorted(numbers)
    missing = [str(n) for n in numbers if n not in available]
    if missing:
        raise DownloadError("В сезоне нет серий: " + ", ".join(missing))
    return [available[n] for n in numbers]


def playlist_duration(client: Player3, url: str) -> float:
    text = client.get(url, headers=client.media_headers).content.decode("utf-8-sig")
    if "#EXT-X-ENDLIST" not in text:
        raise DownloadError("Ожидалась завершённая серия, но поток не содержит EXT-X-ENDLIST.")
    durations = re.findall(r"#EXTINF:([\d.]+)", text)
    if not durations:
        raise DownloadError("В медиаплейлисте нет фрагментов.")
    return sum(map(float, durations))


def ffmpeg_path() -> str:
    installed = None if BUNDLED else shutil.which("ffmpeg")
    if installed:
        return installed
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def safe_name(text: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text).strip(" .")[:100]
    return text or "video"


class Progress:
    def __init__(self, label):
        self.label = label
        self.last = 0

    def __call__(self, data):
        now = time.monotonic()
        if data["status"] == "finished" or now - self.last >= 5:
            self.last = now
            done = data.get("downloaded_bytes", 0) / 1024**2
            index, count = data.get("fragment_index", 0), data.get("fragment_count", 0)
            print(f"{self.label}: {done:.1f} MiB, фрагменты {index}/{count}", flush=True)


def download_track(url: str, path: Path, headers: dict, workers: int, label: str, refresh=None):
    import yt_dlp

    options = {
        "outtmpl": str(path), "quiet": True, "noprogress": True,
        "continuedl": True, "overwrites": False, "nopart": False,
        "retries": 1, "fragment_retries": 1, "skip_unavailable_fragments": False,
        "concurrent_fragment_downloads": workers, "socket_timeout": 15,
        "http_headers": headers, "progress_hooks": [Progress(label)],
        "fixup": "never", "cachedir": False,
    }
    transient = ('timed out', 'timeout', 'connection', 'incomplete', 'network',
                 'http error 403', 'http error 404', 'http error 408', 'http error 410', 'http error 429', 'http error 5',
                 'unable to download fragment', 'remote end', 'unavailable')
    failures = 0
    while True:
        partial = Path(str(path) + '.part')
        previous_size = partial.stat().st_size if partial.exists() else 0
        try:
            options['http_headers'] = headers
            with yt_dlp.YoutubeDL(options) as ydl:
                ydl.process_ie_result({
                    "id": path.stem, "title": label, "url": url, "ext": "ts",
                    "protocol": "m3u8_native", "http_headers": headers,
                }, download=True)
            return
        except yt_dlp.utils.DownloadError as exc:
            if not any(term in str(exc).lower() for term in transient):
                raise
            current_size = partial.stat().st_size if partial.exists() else 0
            failures = 0 if current_size > previous_size else failures + 1
            status = re.search(r"HTTP Error (\d{3})", str(exc), flags=re.I)
            reason = f" (HTTP {status.group(1)})" if status else ""
            if failures >= 6:
                track = "озвучки" if label == "Озвучка" else "видео"
                raise DownloadError(f"Сервер {track} не отдаёт фрагмент{reason}. Скачанные части сохранены.") from exc
            stage = "озвучке" if label == "Озвучка" else "видео"
            print(f"Повторное подключение к {stage} ({failures + 1}/6){reason}. Скачанные части сохранены.", flush=True)
            time.sleep(min(2 * (failures + 1), 10))
            if refresh is not None:
                try:
                    url, headers = refresh()
                except (DownloadError, requests.RequestException) as refresh_error:
                    print(f"Не удалось обновить ссылку: {refresh_error}. Повторяем запрос…", flush=True)


def refresh_hls_track(page_url, season, episode_number, quality, source_id, expected_size, audio_name=None):
    client = Player3(page_url)
    episode = select_episodes(client.episodes, season, str(episode_number))[0]
    for variant, master in client.masters(episode, quick=True):
        if variant.get('hybrid') or variant.get('id') != source_id:
            continue
        choices = [v for v in master.videos if v.quality == quality and (v.width, v.height) == expected_size]
        if audio_name is not None:
            try:
                selected_video, selected = select_streams(master, quality, audio_name)
            except DownloadError:
                continue
            if (selected_video.width, selected_video.height) == expected_size:
                return selected.url, client.media_headers
        elif choices:
            return max(choices, key=lambda v: v.bandwidth).url, client.media_headers
    raise DownloadError('Выбранный поток или его качество больше недоступны.')


def refresh_default(page_url, season, episode_number, variant_id):
    client = Player3(page_url)
    episode = select_episodes(client.episodes, season, str(episode_number))[0]
    variant = next((v for v in episode.get('episodeVariants', [])
                    if v.get('id') == variant_id and v.get('title', '').casefold() == 'default'), None)
    if not variant or not variant.get('filepath'):
        raise DownloadError('Источник Default больше недоступен для этой серии.')
    return variant['filepath'], client.media_headers


def verify_video(ffmpeg: str, path: Path, video: Video, expected_duration: float) -> dict:
    probe = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)],
                           capture_output=True, encoding="utf-8", errors="replace", creationflags=PROCESS_FLAGS)
    details = probe.stderr
    duration_match = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", details)
    dimensions = re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b", details)
    audio_count = len(re.findall(r"Stream #\d+:\d+.*?: Audio:", details))
    if not dimensions or tuple(map(int, dimensions.groups())) != (video.width, video.height):
        raise DownloadError("Разрешение готового файла не совпадает с выбранным потоком.")
    if not duration_match or audio_count != 1:
        raise DownloadError("В готовом файле отсутствует длительность или единственная аудиодорожка.")
    h, m, s = map(float, duration_match.groups())
    duration = h * 3600 + m * 60 + s
    if abs(duration - expected_duration) > 3:
        raise DownloadError(f"Неполный файл: {duration:.2f} с вместо {expected_duration:.2f} с.")
    # Read every audio/video packet; no expensive transcoding and no partial success.
    check = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(path),
                            "-map", "0:v:0", "-map", "0:a:0", "-c", "copy", "-f", "null", "-"],
                           capture_output=True, encoding="utf-8", errors="replace", creationflags=PROCESS_FLAGS)
    if check.returncode:
        raise DownloadError("Проверка потока FFmpeg завершилась ошибкой: " + check.stderr[-1500:])
    return {"width": video.width, "height": video.height, "duration_seconds": duration,
            "audio_streams": audio_count, "packet_check": "passed", "size_bytes": path.stat().st_size}


def fetch_default(client, url: str, work: Path, refresh=None) -> Path:
    """Download the direct source first; probe its local file rather than the unstable CDN."""
    target = work / 'default_source.mp4'
    if target.exists():
        return target
    partial = work / 'default_source.mp4.part'
    headers = client.media_headers
    cdn_url = None
    best_size = partial.stat().st_size if partial.exists() else 0
    failures = 0
    last = 0.0
    while True:
        offset = partial.stat().st_size if partial.exists() else 0
        request_headers = dict(headers)
        if offset:
            request_headers['Range'] = f'bytes={offset}-'
        try:
            with client.get(cdn_url or url, headers=request_headers, stream=True) as response:
                content_type = response.headers.get('Content-Type', '').lower()
                if not content_type.startswith('video/mp4'):
                    raise DownloadError('Источник Default вернул не MP4. Попробуйте позже.')
                if getattr(response, "url", url) != url:
                    cdn_url = response.url
                if offset and response.status_code != 206:
                    raise requests.ConnectionError("Server ignored the resume range")
                size = int(response.headers.get('Content-Length', 0))
                total = size
                if response.status_code == 206:
                    byte_range = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('Content-Range', ''))
                    if not byte_range:
                        raise DownloadError('Сервер вернул неверный диапазон данных.')
                    start, end, total = map(int, byte_range.groups())
                    if start != offset or end < start or end >= total or (size and size != end - start + 1):
                        raise DownloadError('Сервер вернул неверный диапазон данных.')
                count = offset
                with partial.open('ab' if offset else 'wb') as handle:
                    for chunk in response.iter_content(64 * 1024):
                        if not chunk:
                            continue
                        handle.write(chunk)
                        count += len(chunk)
                        if time.monotonic() - last >= 2:
                            last = time.monotonic()
                            print(f'Озвучка: {count / 1024**2:.1f} MiB, фрагменты {count}/{total}', flush=True)
                if total and count != total:
                    raise requests.ConnectionError('Incomplete download')
            partial.replace(target)
            return target
        except (DownloadError, requests.RequestException) as exc:
            text = str(exc).lower()
            transient = ('retryerror', 'connectionerror', 'timeout', 'http 403', 'http 404', 'http 410',
                         'http 429', 'http 500', 'http 502', 'http 503', 'http 504')
            if isinstance(exc, DownloadError) and not any(part in text for part in transient):
                raise DownloadError(f'Источник озвучки Default недоступен: {exc}') from exc
            current = partial.stat().st_size if partial.exists() else 0
            advanced = current > best_size
            failures = 0 if advanced else failures + 1
            best_size = max(best_size, current)
            reason = re.search(r"HTTP \d{3}", str(exc))
            reason = reason.group() if reason else "обрыв соединения"
            if failures >= 8:
                raise DownloadError(f'Сервер озвучки Default недоступен ({reason}). Скачанные части сохранены.') from exc
            print(f'Повторное подключение к озвучке ({failures + 1}/8; {reason}). '
                  f'Сохранено {current / 1024**2:.1f} МБ.', flush=True)
            if not advanced and cdn_url is not None:
                cdn_url = None
            if cdn_url is None and refresh is not None:
                try:
                    url, headers = refresh()
                except DownloadError:
                    pass
            # Ask the player for a CDN redirect with a small range when the
            # gateway fails on a resume request. Only stream from a URL it returned.
            if cdn_url is None and current and failures >= 2:
                try:
                    with client.get(url, headers={**headers, 'Range': 'bytes=0-65535'}, stream=True) as probe:
                        if probe.headers.get('Content-Type', '').lower().startswith('video/mp4'):
                            resolved = getattr(probe, "url", url)
                            if resolved != url:
                                cdn_url = resolved
                except (DownloadError, requests.RequestException):
                    pass
            time.sleep(min(failures + 1, 5))


def save_episode(client: Player3, episode: dict, variant: dict, video: Video, audio: Audio,
                 output: Path, workers: int) -> Path:
    season, number = int(episode["season"]["order"]), int(episode["order"])
    title = client.content.get("slug") or str(client.movie_id)
    stem = f"{safe_name(title)}_S{season:02d}E{number:02d}_{video.quality}p_{safe_name(audio.name)}"
    output.mkdir(parents=True, exist_ok=True)
    target = output / (stem + ".mp4")
    report = output / (stem + ".json")
    ffmpeg = ffmpeg_path()
    if variant.get("hybrid"):
        if variant.get('lazy_default'):
            # A completed synchronized result needs no access to the remote MP4.
            if target.exists() and report.exists():
                existing = json.loads(report.read_text('utf-8'))
                if ((existing.get('episode_id'), existing.get('variant_id'), existing.get('audio'),
                     existing.get('sync_method')) == (episode['id'], variant['id'], audio.name, 'frame_match_v1')):
                    verify_video(ffmpeg, target, video, existing['verification']['duration_seconds'])
                    print(f'Уже скачано и проверено: {target}', flush=True)
                    return target
            work = output / ('.' + stem + f".v{variant['id']}.parts")
            work.mkdir(exist_ok=True)
            print('Этап: озвучка из Default', flush=True)
            def refresh_audio():
                return refresh_default(client.page_url, season, number, variant['id'])
            source_file = fetch_default(client, audio.url, work, refresh=refresh_audio)
            direct = probe_direct(source_file, {})
            if not direct:
                raise DownloadError('Скачанный файл Default повреждён или не содержит видео и звук; файл сохранён для проверки.')
            verify_video(ffmpeg, source_file, direct[0], direct[1])
            variant = {**variant, 'direct_video': direct[0], 'direct_duration': direct[1],
                       'direct_source_file': source_file}
        source_id = variant.get('source_variant_id')
        for attempt in range(4):
            try:
                video_duration = playlist_duration(client, video.url)
                break
            except DownloadError as exc:
                if source_id is None or attempt == 3:
                    raise DownloadError('Не удалось получить список фрагментов видео. Скачанные части сохранены; повторите попытку.') from exc
                print('Повторное подключение к видео; обновляем ссылку…', flush=True)
                time.sleep(min(2 * (attempt + 1), 8))
                try:
                    new_url, new_headers = refresh_hls_track(client.page_url, season, number, video.quality,
                                                                source_id, (video.width, video.height))
                    video = Video(new_url, video.width, video.height, video.quality, video.audio_group, video.bandwidth)
                    client.media_headers = new_headers
                except DownloadError:
                    continue
        audio_duration = variant["direct_duration"]
        if abs(video_duration - audio_duration) > 5:
            print(f"Длительности источников различаются: видео {video_duration:.1f} с, "
                  f"озвучка {audio_duration:.1f} с. Проверьте синхронизацию готового файла.", flush=True)
        metadata = None
        if target.exists():
            if not report.exists():
                raise DownloadError(f"Файл уже существует без отчёта: {target}")
            metadata = json.loads(report.read_text("utf-8"))
            if (metadata.get("episode_id"), metadata.get("variant_id"), metadata.get("audio")) != (episode["id"], variant["id"], audio.name):
                raise DownloadError("Существующий файл имеет другие метаданные; выберите другую папку.")
            if metadata.get("sync_method") == "frame_match_v1":
                verify_video(ffmpeg, target, video, max(video_duration, audio_duration + metadata["audio_delay_seconds"]))
                print(f"Уже скачано и проверено: {target}")
                return target
        work = output / ("." + stem + f".v{variant['id']}.parts")
        work.mkdir(exist_ok=True)
        direct_variant = {k: v for k, v in variant.items() if k not in ("hybrid", "direct_video")}
        source_file = variant.get('direct_source_file')
        if source_file is None:
            source_file = save_episode(client, episode, direct_variant, variant["direct_video"], audio, work, workers)
        video_file = target if metadata is not None else work / "video.ts"
        if metadata is None:
            print('Этап: видео', flush=True)
            if source_id is not None:
                def refresh():
                    return refresh_hls_track(client.page_url, season, number, video.quality,
                                                source_id, (video.width, video.height))
                download_track(video.url, video_file, client.media_headers, workers, "Видео", refresh=refresh)
            else:
                download_track(video.url, video_file, client.media_headers, workers, "Видео")
        from sync_match import find_audio_offset, MatchError
        print("Сопоставляем кадры и определяем синхронизацию звука…", flush=True)
        try:
            audio_delay = find_audio_offset(ffmpeg, video_file, source_file, video_duration, audio_duration, PROCESS_FLAGS)
        except MatchError as exc:
            raise DownloadError(f"{exc} Исходные файлы сохранены; попробуйте качество 480p или другую озвучку.") from exc
        print(f"Определён сдвиг звука: {audio_delay:+g} с.", flush=True)
        if metadata is not None:
            from sync_audio import shifted_copy
            correction = round(audio_delay - float(metadata.get("audio_delay_seconds", 0)), 3)
            corrected = target.with_name(f"{target.stem}_auto_sync_{audio_delay:+g}s{target.suffix}")
            corrected_report = corrected.with_suffix(".json")
            if corrected.exists() or corrected_report.exists():
                if not corrected.exists() or not corrected_report.exists():
                    raise DownloadError(f"Файл или отчёт уже существует: {corrected}")
                corrected_metadata = json.loads(corrected_report.read_text("utf-8"))
                if (corrected_metadata.get("episode_id"), corrected_metadata.get("variant_id"),
                    corrected_metadata.get("audio"), corrected_metadata.get("audio_delay_seconds"),
                    corrected_metadata.get("sync_method")) != (episode["id"], variant["id"], audio.name,
                                                               audio_delay, "frame_match_v1"):
                    raise DownloadError("Существующая исправленная копия имеет другие метаданные.")
                verify_video(ffmpeg, corrected, video, max(video_duration, audio_duration + audio_delay))
            else:
                print("Создаём синхронизированную копию существующего файла…", flush=True)
                corrected = shifted_copy(target, correction, corrected)
                verification = verify_video(ffmpeg, corrected, video, max(video_duration, audio_duration + audio_delay))
                corrected_metadata = {**metadata, "audio_delay_seconds": audio_delay,
                                      "sync_method": "frame_match_v1", "verification": verification}
                corrected_report.write_text(json.dumps(corrected_metadata, ensure_ascii=False, indent=2) + "\n", "utf-8")
            print(f"Готово: {corrected}", flush=True)
            return corrected
        partial = work / "merged.mp4"
        print("Объединение видео и озвучки без перекодирования…", flush=True)
        mux = subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y",
                              "-i", str(video_file), "-itsoffset", str(audio_delay), "-i", str(source_file), "-map", "0:v:0",
                              "-map", "1:a:0", "-c", "copy", "-movflags", "+faststart", str(partial)],
                             capture_output=True, encoding="utf-8", errors="replace", creationflags=PROCESS_FLAGS)
        if mux.returncode:
            raise DownloadError("FFmpeg не смог собрать MP4: " + mux.stderr[-1500:])
        print("Проверка разрешения, длительности и всех пакетов файла…", flush=True)
        verification = verify_video(ffmpeg, partial, video, max(video_duration, audio_duration + audio_delay))
        metadata = {"page": client.page_url, "player": 3, "content_id": client.movie_id,
                    "episode_id": episode["id"], "variant_id": variant["id"], "season": season,
                    "episode": number, "quality_label": f"{video.quality}p", "audio": audio.name,
                    "source_video_seconds": video_duration, "source_audio_seconds": audio_duration,
                    "audio_delay_seconds": audio_delay, "sync_method": "frame_match_v1",
                    "downloaded_at": datetime.now(timezone.utc).isoformat(), "verification": verification}
        report.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", "utf-8")
        partial.replace(target)
        video_file.unlink()
        source_file.unlink()
        source_file.with_suffix(".json").unlink(missing_ok=True)
        if not any(work.iterdir()):
            work.rmdir()
        print(f"Готово: {target}", flush=True)
        return target
    if "direct_duration" in variant:
        expected = variant["direct_duration"]
        if target.exists():
            verify_video(ffmpeg, target, video, expected)
            if not report.exists():
                raise DownloadError(f"Файл уже существует без отчёта: {target}")
            metadata = json.loads(report.read_text("utf-8"))
            if (metadata.get("episode_id"), metadata.get("variant_id"), metadata.get("audio")) != (episode["id"], variant["id"], audio.name):
                raise DownloadError("Существующий файл имеет другие метаданные; выберите другую папку.")
            print(f"Уже скачано и проверено: {target}")
            return target
        partial = output / (stem + ".mp4.part")
        last = 0
        failures = 0
        while True:
            offset = partial.stat().st_size if partial.exists() else 0
            headers = dict(client.media_headers)
            if offset:
                headers["Range"] = f"bytes={offset}-"
            try:
                with client.get(video.url, headers=headers, stream=True) as response:
                    if offset and response.status_code != 206:
                        offset = 0
                    if offset and not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                        raise DownloadError("Сервер вернул неверный диапазон данных.")
                    total = int(response.headers.get("Content-Length", 0)) + offset
                    downloaded = offset
                    with partial.open("ab" if offset else "wb") as handle:
                        for chunk in response.iter_content(64 * 1024):
                            if not chunk:
                                continue
                            handle.write(chunk)
                            downloaded += len(chunk)
                            if time.monotonic() - last >= 2:
                                last = time.monotonic()
                                print(f"Видео: {downloaded / 1024**2:.1f} MiB, фрагменты {downloaded}/{total}", flush=True)
                    if total and downloaded != total:
                        raise requests.ConnectionError("Incomplete download")
                break
            except (requests.RequestException, DownloadError):
                current_size = partial.stat().st_size if partial.exists() else 0
                failures = 0 if current_size > offset else failures + 1
                if failures >= 10:
                    raise DownloadError("Сервер прервал скачивание. Повторите попытку для докачки.")
                print("Повторное подключение…", flush=True)
                time.sleep(min(failures + 1, 5))
        print("Проверка разрешения, длительности и всех пакетов файла…", flush=True)
        verification = verify_video(ffmpeg, partial, video, expected)
        metadata = {"page": client.page_url, "player": 3, "content_id": client.movie_id,
                    "episode_id": episode["id"], "variant_id": variant["id"], "season": season,
                    "episode": number, "quality_label": f"{video.quality}p", "audio": audio.name,
                    "expected_duration_seconds": expected, "downloaded_at": datetime.now(timezone.utc).isoformat(),
                    "verification": verification}
        report.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", "utf-8")
        partial.replace(target)
        print(f"Готово: {target}", flush=True)
        return target
    video_duration = playlist_duration(client, video.url)
    audio_duration = playlist_duration(client, audio.url)
    # Some source dubs extend beyond the last video frame. Preserve both tracks as supplied.
    expected_duration = max(video_duration, audio_duration)
    if abs(video_duration - audio_duration) > 3:
        print(f"Длительности источника: видео {video_duration:.1f} с, озвучка {audio_duration:.1f} с. "
              "Обе дорожки будут сохранены полностью.", flush=True)
    if target.exists():
        verify_video(ffmpeg, target, video, expected_duration)
        if not report.exists():
            raise DownloadError(f"Файл уже существует без отчёта об озвучке: {target}")
        metadata = json.loads(report.read_text("utf-8"))
        if (metadata.get("episode_id"), metadata.get("variant_id"), metadata.get("audio")) != (episode["id"], variant["id"], audio.name):
            raise DownloadError("Существующий файл имеет другие метаданные; выберите другую папку.")
        print(f"Уже скачано и проверено: {target}")
        return target
    # Stable paths let yt-dlp resume fragments after restarting with fresh signed URLs.
    work = output / ("." + stem + f".v{variant['id']}.parts")
    work.mkdir(exist_ok=True)
    video_file, audio_file = work / "video.ts", work / "audio.ts"
    def refresh_track(audio_name=None):
        return refresh_hls_track(client.page_url, season, number, video.quality, variant["id"],
                                 (video.width, video.height), audio_name)

    download_track(video.url, video_file, client.media_headers, workers, "Видео", refresh=refresh_track)
    download_track(audio.url, audio_file, client.media_headers, workers, "Озвучка",
                   refresh=lambda: refresh_track(audio.name))
    partial = work / "merged.mp4"
    language = audio.language or ("rus" if "(rus)" in audio.name.lower() else "und")
    print("Объединение видео и озвучки без перекодирования…", flush=True)
    mux = subprocess.run([
        ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y", "-i", str(video_file),
        "-i", str(audio_file), "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
        "-metadata", f"title={title} S{season:02d}E{number:02d}",
        "-metadata:s:a:0", f"title={audio.name}", "-metadata:s:a:0", f"language={language}",
        "-movflags", "+faststart", str(partial),
    ], capture_output=True, encoding="utf-8", errors="replace", creationflags=PROCESS_FLAGS)
    if mux.returncode:
        raise DownloadError("FFmpeg не смог собрать MP4: " + mux.stderr[-1500:])
    print("Проверка разрешения, длительности и всех пакетов файла…", flush=True)
    verification = verify_video(ffmpeg, partial, video, expected_duration)
    metadata = {
        "page": client.page_url, "player": 3, "content_id": client.movie_id,
        "episode_id": episode["id"], "variant_id": variant["id"],
        "season": season, "episode": number, "quality_label": f"{video.quality}p",
        "audio": audio.name, "expected_duration_seconds": round(expected_duration, 3),
        "source_video_seconds": round(video_duration, 3), "source_audio_seconds": round(audio_duration, 3),
        "downloaded_at": datetime.now(timezone.utc).isoformat(), "verification": verification,
    }
    report.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", "utf-8")
    partial.replace(target)
    for track in (video_file, audio_file):
        track.unlink()
    if not any(work.iterdir()):
        work.rmdir()
    print(f"Готово: {target}", flush=True)
    return target


def main(argv=None) -> int:
    import yt_dlp

    parser = argparse.ArgumentParser(description="Скачивание сериалов с uakinogo, исключительно из Плеера 3.")
    parser.add_argument("url", help="Адрес страницы сериала")
    parser.add_argument("--season", type=int, default=1)
    parser.add_argument("--episode", default="1", help="4, 1-4, 1,3,5 или all")
    parser.add_argument("--quality", type=int, default=1080, help="Метка качества в плеере (по умолчанию 1080)")
    parser.add_argument("--audio", help="Название озвучки; точное название предпочтительнее")
    parser.add_argument("--output", type=Path, default=ROOT / "downloads")
    parser.add_argument("--workers", type=int, default=8, help="Параллельные фрагменты (1–16)")
    parser.add_argument("--list", action="store_true", help="Показать серии, качество и озвучки без скачивания")
    parser.add_argument("--dry-run", action="store_true", help="Проверить выбор без скачивания видео")
    args = parser.parse_args(argv)
    if args.season < 1 or args.quality < 1 or not 1 <= args.workers <= 16:
        parser.error("Сезон и качество должны быть положительными; --workers от 1 до 16.")
    if not args.list and not args.audio:
        parser.error("Укажите --audio или используйте --list для просмотра озвучек.")
    try:
        client = Player3(args.url)
        episodes = select_episodes(client.episodes, args.season, args.episode)
        for episode in episodes:
            print(f"Плеер 3 · сезон {args.season} · серия {episode['order']}", flush=True)
            errors, selected, listed = [], None, False
            for variant, master in client.masters(episode):
                if args.list:
                    listed = listed or bool(master.videos)
                    print(f"  Вариант: {variant['title']}")
                    for video in master.videos:
                        print(f"  {video.quality}p ({video.width}×{video.height})")
                        for audio in master.audios:
                            if audio.group == video.audio_group:
                                print(f"    {audio.name}")
                    continue
                try:
                    video, audio = select_streams(master, args.quality, args.audio)
                    selected = variant, video, audio
                    break
                except DownloadError as exc:
                    errors.append(str(exc))
            if args.list:
                if not listed:
                    raise DownloadError("В Плеере 3 не найден поддерживаемый HLS-поток с выбором качества.")
                continue
            if selected is None:
                raise DownloadError("\n".join(errors) or "Не найден поддерживаемый HLS-поток в Плеере 3.")
            variant, video, audio = selected
            print(f"Выбрано: {video.quality}p ({video.width}×{video.height}), {audio.name}", flush=True)
            if not args.dry_run:
                save_episode(client, episode, variant, video, audio, args.output.resolve(), args.workers)
        return 0
    except (DownloadError, yt_dlp.utils.DownloadError, OSError, ValueError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nЗагрузка прервана. Повторите команду для докачки.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
