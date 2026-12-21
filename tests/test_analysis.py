import json
import os
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from analysis import analyze_recording, analyze_wav_bytes, decode_wav, extract_features, load_wav, segment  # noqa: E402
from analysis.classify import classify_element, score_states, segment_flags  # noqa: E402
from analysis.service import LiveAnalyzer  # noqa: E402

SR = 22050
SAMPLE = os.path.join(ROOT, "resources", "sounds", "Budgie Sounds 1_0.wav")


def _t(dur):
    return np.arange(int(SR * dur)) / SR


def _wav_bytes(x, sr=SR, channels=2):
    import io
    import wave

    pcm = np.clip(x, -1, 1)
    pcm16 = (pcm * 32767).astype("<i2")
    if channels > 1:
        pcm16 = np.repeat(pcm16[:, None], channels, axis=1).reshape(-1)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm16.tobytes())
    return buf.getvalue()


def test_decode_wav_resamples_stereo_to_mono_float():
    x, sr = load_wav(SAMPLE)
    assert sr == 22050
    assert x.ndim == 1
    assert x.dtype == np.float32
    assert abs(x.size / sr - 8.44) < 0.05
    assert np.abs(x).max() <= 1.0


def test_segment_finds_three_bursts():
    x = np.zeros(int(SR * 2.0), dtype=np.float32)
    burst = 0.4 * np.sin(2 * np.pi * 2000 * _t(0.15)).astype(np.float32)
    starts = [0.2, 0.7, 1.2]
    for s in starts:
        i = int(SR * s)
        x[i : i + burst.size] = burst
    segs = segment(x, SR)
    assert len(segs) == 3
    for seg, s in zip(segs, starts):
        assert abs(seg.start_ms - s * 1000) < 25
        assert abs(seg.duration_ms - 150) < 35


def test_segment_silence_returns_empty():
    assert segment(np.zeros(SR, dtype=np.float32), SR) == []


def test_element_classification_synthetic():
    rng = np.random.default_rng(0)
    cases = {
        "long_harmonic": 0.5 * np.sin(2 * np.pi * 2000 * _t(0.2)),
        "short_harmonic": 0.5 * np.sin(2 * np.pi * 2000 * _t(0.05)),
        "noisy": 0.3 * rng.standard_normal(int(SR * 0.15)),
        "complex_phrase": np.concatenate(
            [np.sin(2 * np.pi * 2500 * _t(0.04)) * np.hanning(int(SR * 0.04)) * 0.5 for _ in range(5)]
        ),
    }
    click = np.zeros(int(SR * 0.006))
    click[: int(SR * 0.002)] = np.hanning(int(SR * 0.002))
    cases["click"] = click

    t = _t(0.3)
    inst = 2500 + 900 * np.sin(2 * np.pi * 2.0 * t)
    alarm = 0.5 * np.sin(2 * np.pi * np.cumsum(inst) / SR) * (0.45 + 0.55 * np.sin(2 * np.pi * 10 * t))
    cases["alarm"] = alarm

    for expected, x in cases.items():
        feat = extract_features(x.astype(np.float32), SR, None)
        feat["rel_db"] = 0.0
        etype, conf, _ = classify_element(feat)
        assert etype == expected, (expected, etype, feat)
        assert 0.0 < conf <= 0.9


def test_state_scoring_prefers_dominant_pattern():
    base = {
        "duration_ms": 300,
        "rel_db": 0.0,
        "dominant_hz": 2500,
        "flatness": 0.02,
        "onset_count": 5,
        "fm_span_ratio": 0.5,
        "am_depth_db": 10,
        "am_rate_hz": 5,
    }
    warble = []
    for i in range(8):
        f = dict(base, type=["complex_phrase", "short_harmonic", "click"][i % 3])
        warble.append({"type": f["type"], "duration_ms": 300, "features": f, "flags": segment_flags(f, f["type"])})
    res = score_states(warble, 4.0)
    assert res["winning"] == "chatter"

    alarm_feat = dict(base, type="alarm")
    alarm_segs = [
        {"type": "alarm", "duration_ms": 300, "features": alarm_feat, "flags": segment_flags(alarm_feat, "alarm")}
    ]
    res = score_states(alarm_segs, 4.0)
    assert res["winning"] == "alarm"

    assert score_states([], 4.0)["winning"] == "calm"


def test_analyze_real_sample_end_to_end():
    with open(SAMPLE, "rb") as f:
        result = analyze_wav_bytes(f.read())
    assert result["n_segments"] > 0
    assert result["summary"]["state"] in ("alarm", "begging", "contact", "chatter", "calm")
    assert result["summary"]["state"] == "chatter"
    assert 0.3 <= result["summary"]["state_confidence"] <= 0.85
    assert len(result["windows"]) >= 1
    assert result["disclaimer"]
    json.dumps(result)  # 必须可 JSON 序列化


def test_analyze_recording_rejects_unreadable_wav():
    with pytest.raises(Exception):
        decode_wav(b"not a wav file")


def test_live_analyzer_emits_detection_after_utterance():
    sr = 16000
    live = LiveAnalyzer(sr=sr, silence_ms=200.0)
    chunk = 512
    silence = np.zeros(chunk, dtype=np.float32)
    events = []
    for _ in range(10):
        events.append(live.push(silence))
    tone = (0.35 * np.sin(2 * np.pi * 2500 * np.arange(int(sr * 0.5)) / sr)).astype(np.float32)
    for i in range(0, tone.size - chunk + 1, chunk):
        events.append(live.push(tone[i : i + chunk]))
    for _ in range(15):
        events.append(live.push(silence))
    events = [e for e in events if e]
    assert len(events) == 1
    ev = events[0]
    assert ev["kind"] == "detection"
    assert ev["result"]["n_segments"] >= 1
    assert ev["utterance_end_s"] > ev["utterance_start_s"]
    json.dumps(ev)


def test_live_analyzer_ignores_silence():
    live = LiveAnalyzer(sr=16000, silence_ms=200.0)
    silence = np.zeros(512, dtype=np.float32)
    for _ in range(30):
        assert live.push(silence) is None
