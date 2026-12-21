import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from audio_io import PLAYBACK_CHANNELS, SAMPLE_RATE, decode_for_playback  # noqa: E402

SAMPLE = os.path.join(ROOT, "resources", "sounds", "Budgie Sounds 1_0.wav")


def test_decode_for_playback_stereo_pcm16_at_48k():
    with open(SAMPLE, "rb") as f:
        pcm, frames, duration_s = decode_for_playback(f.read())
    assert len(pcm) == frames * PLAYBACK_CHANNELS * 2
    assert abs(duration_s - 8.44) < 0.05
    assert abs(frames / SAMPLE_RATE - duration_s) < 1e-6
    stereo = np.frombuffer(pcm, dtype="<i2").reshape(-1, PLAYBACK_CHANNELS)
    assert np.array_equal(stereo[:, 0], stereo[:, 1])
    assert 0 < np.abs(stereo).max() <= 32767
