"""Download only a selected Player 3 audio track, without retaining video."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

import yt_dlp

from download_video import (
    Audio,
    DownloadError,
    Player3,
    PROCESS_FLAGS,
    ROOT,
    Video,
    download_track,
    fetch_default,
    ffmpeg_path,
    normalized_audio,
    playlist_duration,
    refresh_default,
    safe_name,
    select_episodes,
    select_streams,
)


def inspect_audio(ffmpeg: str, path: Path) -> tuple[str, float, int]:
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True,
        encoding="utf-8", errors="replace", creationflags=PROCESS_FLAGS,
    )
    details = result.stderr
    duration = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", details)
    audio = re.findall(r"Stream #\d+:\d+.*?: Audio: ([^,\s]+)", details)
    video_count = len(re.findall(r"Stream #\d+:\d+.*?: Video:", details))
    if not duration or not audio:
        raise DownloadError("В исходном файле не найдена аудиодорожка или её длительность.")
    hours, minutes, seconds = map(float, duration.groups())
    return audio[0].lower(), hours * 3600 + minutes * 60 + seconds, video_count


def audio_extension(codec: str) -> str:
    return ".m4a" if codec in {"aac", "alac", "mp3"} else ".mka"


def verify_audio(ffmpeg: str, path: Path, expected_duration: float) -> dict:
    codec, duration, video_count = inspect_audio(ffmpeg, path)
    if video_count:
        raise DownloadError("В готовом аудиофайле остался видеопоток.")
    if abs(duration - expected_duration) > 3:
        raise DownloadError(f"Неполная аудиодорожка: {duration:.2f} с вместо {expected_duration:.2f} с.")
    check = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(path),
         "-map", "0:a:0", "-c", "copy", "-f", "null", "-"],
        capture_output=True, encoding="utf-8", errors="replace", creationflags=PROCESS_FLAGS,
    )
    if check.returncode:
        raise DownloadError("Проверка аудиопотока FFmpeg завершилась ошибкой: " + check.stderr[-1500:])
    return {
        "codec": codec, "duration_seconds": duration, "audio_streams": 1,
        "video_streams": 0, "packet_check": "passed", "size_bytes": path.stat().st_size,
    }


def refresh_audio_track(page_url: str, season: int, episode_number: int, variant_id: int,
                        quality: int, audio_name: str) -> tuple[str, dict]:
    client = Player3(page_url)
    episode = select_episodes(client.episodes, season, str(episode_number))[0]
    for variant, master in client.masters(episode, quick=True):
        if variant.get("hybrid") or variant.get("id") != variant_id:
            continue
        try:
            _, selected = select_streams(master, quality, audio_name)
            return selected.url, client.media_headers
        except DownloadError:
            continue
    raise DownloadError("Выбранная аудиодорожка больше недоступна.")


def _existing_result(output: Path, stem: str, report: Path):
    candidates = [output / (stem + extension) for extension in (".m4a", ".mka")]
    existing = [path for path in candidates if path.exists()]
    if not existing:
        return None, None
    if len(existing) != 1 or not report.exists():
        raise DownloadError("Найдена неполная или неоднозначная предыдущая загрузка.")
    return existing[0], json.loads(report.read_text("utf-8"))


def save_audio(client: Player3, episode: dict, variant: dict, video: Video, audio: Audio,
               output: Path, workers: int) -> Path:
    season, number = int(episode["season"]["order"]), int(episode["order"])
    title = client.content.get("slug") or str(client.movie_id)
    stem = f"{safe_name(title)}_S{season:02d}E{number:02d}_{safe_name(audio.name)}"
    output.mkdir(parents=True, exist_ok=True)
    report = output / (stem + ".json")
    ffmpeg = ffmpeg_path()
    existing, metadata = _existing_result(output, stem, report)
    if existing is not None:
        expected_identity = (episode["id"], variant["id"], audio.name, video.quality)
        actual_identity = (metadata.get("episode_id"), metadata.get("variant_id"),
                           metadata.get("audio"), metadata.get("quality"))
        if actual_identity != expected_identity:
            raise DownloadError("Существующий аудиофайл имеет другие метаданные.")
        verify_audio(ffmpeg, existing, float(metadata["source_audio_seconds"]))
        print(f"Уже скачано и проверено: {existing}", flush=True)
        return existing

    work = output / ("." + stem + f".v{variant['id']}.audio.parts")
    work.mkdir(exist_ok=True)
    direct_source = variant.get("hybrid") or audio.group == "direct"
    if direct_source:
        print("Этап: озвучка из Default", flush=True)

        def refresh():
            return refresh_default(client.page_url, season, number, variant["id"])

        source = fetch_default(client, audio.url, work, refresh=refresh)
        codec, expected_duration, _ = inspect_audio(ffmpeg, source)
    else:
        print("Этап: аудиодорожка", flush=True)
        expected_duration = playlist_duration(client, audio.url)
        source = work / "audio.ts"

        def refresh():
            return refresh_audio_track(client.page_url, season, number, variant["id"], video.quality, audio.name)

        download_track(audio.url, source, client.media_headers, workers, "Озвучка", refresh=refresh)
        codec, downloaded_duration, _ = inspect_audio(ffmpeg, source)
        if abs(downloaded_duration - expected_duration) > 3:
            raise DownloadError("Скачанная аудиодорожка имеет неверную длительность.")

    extension = audio_extension(codec)
    target = output / (stem + extension)
    partial = work / ("extracted" + extension)
    language = audio.language or ("rus" if "(rus)" in audio.name.lower() else "und")
    command = [
        ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y", "-i", str(source),
        "-map", "0:a:0", "-vn", "-c:a", "copy",
        "-metadata", f"title={title} S{season:02d}E{number:02d}",
        "-metadata:s:a:0", f"title={audio.name}", "-metadata:s:a:0", f"language={language}",
    ]
    if extension == ".m4a":
        command += ["-movflags", "+faststart"]
    print("Извлекаем аудио без перекодирования…", flush=True)
    mux = subprocess.run(command + [str(partial)], capture_output=True, encoding="utf-8",
                         errors="replace", creationflags=PROCESS_FLAGS)
    if mux.returncode:
        raise DownloadError("FFmpeg не смог извлечь аудио: " + mux.stderr[-1500:])
    print("Проверяем готовый аудиофайл…", flush=True)
    verification = verify_audio(ffmpeg, partial, expected_duration)
    metadata = {
        "page": client.page_url, "player": 3, "content_id": client.movie_id,
        "episode_id": episode["id"], "variant_id": variant["id"], "season": season,
        "episode": number, "quality": video.quality, "audio": audio.name,
        "source_audio_seconds": round(expected_duration, 3),
        "downloaded_at": datetime.now(timezone.utc).isoformat(), "verification": verification,
    }
    report.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", "utf-8")
    partial.replace(target)
    source.unlink(missing_ok=True)
    source.with_suffix(source.suffix + ".part").unlink(missing_ok=True)
    Path(str(source) + ".ytdl").unlink(missing_ok=True)
    if not any(work.iterdir()):
        work.rmdir()
    print(f"Готово: {target}", flush=True)
    return target


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Скачивание только выбранной озвучки из Плеера 3.")
    parser.add_argument("url", help="Адрес страницы сериала")
    parser.add_argument("--season", type=int, default=1)
    parser.add_argument("--episode", default="1")
    parser.add_argument("--quality", type=int, default=1080)
    parser.add_argument("--audio", required=True)
    parser.add_argument("--output", type=Path, default=ROOT / "audio_downloads")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.season < 1 or args.quality < 1 or not 1 <= args.workers <= 16:
        parser.error("Сезон и качество должны быть положительными; --workers от 1 до 16.")
    try:
        client = Player3(args.url)
        episodes = select_episodes(client.episodes, args.season, args.episode)
        for episode in episodes:
            print(f"Плеер 3 · сезон {args.season} · серия {episode['order']}", flush=True)
            errors, selected = [], None
            for variant, master in client.masters(episode):
                try:
                    video, audio = select_streams(master, args.quality, args.audio)
                    selected = variant, video, audio
                    break
                except DownloadError as exc:
                    errors.append(str(exc))
            if selected is None:
                raise DownloadError("\n".join(errors) or "В Плеере 3 не найдена выбранная озвучка.")
            variant, video, audio = selected
            print(f"Выбрано: {audio.name} (источник {video.quality}p)", flush=True)
            if not args.dry_run:
                save_audio(client, episode, variant, video, audio, args.output.resolve(), args.workers)
        return 0
    except (DownloadError, yt_dlp.utils.DownloadError, OSError, ValueError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nЗагрузка прервана. Повторная попытка продолжит её.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
