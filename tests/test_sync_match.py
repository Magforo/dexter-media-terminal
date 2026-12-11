import random
import unittest
from unittest.mock import patch

from sync_match import MatchError, _match_offset, find_audio_offset


class FrameMatchingTests(unittest.TestCase):
    def test_finds_leading_intro_in_audio_source(self):
        rng = random.Random(1337)
        def frame():
            raw = [rng.uniform(-1, 1) for _ in range(64)]
            norm = sum(x*x for x in raw) ** 0.5
            return [x / norm for x in raw]
        video = [frame() for _ in range(240)]
        intro = [frame() for _ in range(33)]
        self.assertEqual(_match_offset(video, intro + video), -8.25)

    def test_rejects_unrelated_frames(self):
        rng = random.Random(1337)
        def frames():
            return [[rng.choice((-0.125, 0.125)) for _ in range(64)] for _ in range(240)]
        with self.assertRaises(MatchError):
            _match_offset(frames(), frames())

    def test_rejects_offset_that_changes_during_episode(self):
        with patch('sync_match._frames', return_value=[]), patch('sync_match._match_offset', side_effect=[-8, -8, -3, -8, -8]):
            with self.assertRaisesRegex(MatchError, 'меняется'):
                find_audio_offset('ffmpeg', 'video', 'source', 1000, 1000)

    def test_skips_one_scene_that_cannot_be_matched(self):
        offsets = [2, 2, MatchError('weak scene'), 2, 2]
        with patch('sync_match._frames', return_value=[]), patch('sync_match._match_offset', side_effect=offsets):
            self.assertEqual(find_audio_offset('ffmpeg', 'video', 'source', 1000, 1000), 2)

    def test_requires_two_reliable_matches_for_a_full_episode(self):
        offsets = [2] + [MatchError('weak scene')] * 4
        with patch('sync_match._frames', return_value=[]), patch('sync_match._match_offset', side_effect=offsets):
            with self.assertRaisesRegex(MatchError, 'надёжно'):
                find_audio_offset('ffmpeg', 'video', 'source', 1000, 1000)


if __name__ == '__main__':
    unittest.main()
