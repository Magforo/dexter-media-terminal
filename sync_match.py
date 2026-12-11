"""Estimate the offset between two video editions from matching picture frames."""
import math
import statistics
import subprocess


class MatchError(Exception):
    pass


def _frames(ffmpeg, path, start, flags):
    cmd = [ffmpeg, '-nostdin', '-v', 'error', '-ss', str(start), '-i', str(path),
           '-t', '60', '-an', '-vf', 'fps=4,scale=24:14,format=gray',
           '-f', 'rawvideo', '-']
    result = subprocess.run(cmd, capture_output=True, creationflags=flags, timeout=180)
    if result.returncode:
        raise MatchError('Не удалось прочитать кадры одного из источников.')
    size = 24 * 14
    frames = []
    for offset in range(0, len(result.stdout) - size + 1, size):
        frame = result.stdout[offset:offset + size]
        mean = sum(frame) / size
        values = [v - mean for v in frame]
        norm = math.sqrt(sum(v * v for v in values))
        frames.append([v / norm for v in values] if norm > 100 else None)
    return frames


def _match_offset(video_frames, source_frames):
    scores = []
    for shift in range(-120, 121):
        similarities = []
        for i in range(0, len(video_frames), 4):
            j = i + shift
            if 0 <= j < len(source_frames) and video_frames[i] and source_frames[j]:
                similarities.append(sum(a * b for a, b in zip(video_frames[i], source_frames[j])))
        if len(similarities) >= 15:
            scores.append((statistics.median(similarities), shift))
    if not scores:
        raise MatchError('Недостаточно совпадающих кадров для синхронизации.')
    best, shift = max(scores)
    alternatives = [score for score, other in scores if abs(other - shift) > 4]
    if best < 0.6 or (alternatives and best - max(alternatives) < 0.08):
        raise MatchError('Не удалось надёжно сопоставить кадры двух версий.')
    # Positive frame displacement means the source audio starts later in its file.
    return -shift / 4


def find_audio_offset(ffmpeg, video, source, video_duration, source_duration, flags=0):
    shortest = min(video_duration, source_duration)
    starts = [0]
    if shortest >= 180:
        # Some scenes (long fades, credits, repeated dark frames) do not contain
        # enough unique picture information for a trustworthy match.  Sample
        # several parts of the episode so one such scene cannot abort an
        # otherwise unambiguous comparison.
        starts += [int(shortest * fraction) for fraction in (0.2, 0.45, 0.65, 0.8)]
    offsets = []
    errors = []
    for start in starts:
        try:
            offsets.append(_match_offset(_frames(ffmpeg, video, start, flags),
                                         _frames(ffmpeg, source, start, flags)))
        except (MatchError, OSError, subprocess.TimeoutExpired) as exc:
            errors.append(exc)
    required = 2 if shortest >= 180 else 1
    if len(offsets) < required:
        raise MatchError('Не удалось надёжно сопоставить кадры двух версий.') from (errors[-1] if errors else None)
    if max(offsets) - min(offsets) > 0.5:
        raise MatchError('Смещение меняется по ходу серии: одним сдвигом звук не синхронизировать.')
    return statistics.median(offsets)
