import json
import os
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from analysis import analyze_recording, analyze_wav_bytes, decode_wav, extract_features, load_wav, segment  # noqa: E402
from analysis.classify import classify_element, full_band_supports_bird, score_states, segment_flags  # noqa: E402
from analysis.flap import analyze_flap  # noqa: E402
from analysis.reference import (  # noqa: E402
    FLAP_SIM_THRESHOLD,
    REFERENCES,
    flap_match_ok,
    match_references,
)
from analysis.service import LiveAnalyzer, _summary  # noqa: E402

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


def test_soft_noisy_cluck_is_detected_as_bird_call():
    feat = {
        "duration_ms": 230,
        "dominant_hz": 3300,
        "flatness": 0.24,
        "harmonicity": 0.55,
        "fm_span_ratio": 0.50,
        "vhigh_ratio": 0.04,
        "bird_band_ratio": 0.70,
        "low_band_ratio": 0.25,
        "rel_db": -4.8,
        "onset_count": 1,
        "am_depth_db": 3,
        "am_rate_hz": 4,
        "rise_ratio": 0.2,
    }
    etype, _, _ = classify_element(feat)
    assert etype == "noisy"
    assert segment_flags(feat, etype)["bird_like"] is False
    flags = segment_flags(feat, etype, chirp_like=True)
    assert flags["bird_like"] is True
    assert flags["cluck_like"] is True
    assert flags["chirp_like"] is True
    assert flags["contact_like"] is True
    seg = {"type": etype, "duration_ms": feat["duration_ms"], "features": feat, "flags": flags}
    assert score_states([seg], 2.0)["winning"] == "contact"


def test_hum_masked_angry_cluck_is_detected():
    feat = {
        "duration_ms": 418,
        "dominant_hz": 3165,
        "flatness": 0.21,
        "harmonicity": 0.81,
        "fm_span_ratio": 0.54,
        "vhigh_ratio": 0.007,
        "bird_band_ratio": 0.26,
        "low_band_ratio": 0.74,
        "rel_db": 4.0,
        "onset_count": 2,
        "am_depth_db": 6,
        "am_rate_hz": 5,
        "rise_ratio": 0.2,
    }
    etype, _, _ = classify_element(feat)
    assert etype == "noisy"
    flags = segment_flags(feat, etype, chirp_like=True)
    assert flags["bird_like"] is True
    assert flags["cluck_like"] is True
    assert flags["chirp_like"] is True
    seg = {"type": etype, "duration_ms": feat["duration_ms"], "features": feat, "flags": flags}
    assert score_states([seg], 2.0)["winning"] == "contact"


def test_low_frequency_object_noise_is_not_cluck():
    feat = {
        "duration_ms": 475,
        "dominant_hz": 2261,
        "flatness": 0.295,
        "harmonicity": 0.54,
        "fm_span_ratio": 0.25,
        "vhigh_ratio": 0.07,
        "bird_band_ratio": 0.69,
        "low_band_ratio": 0.24,
        "rel_db": 0.0,
        "onset_count": 2,
        "am_depth_db": 5,
        "am_rate_hz": 5,
        "rise_ratio": 0.2,
    }
    etype, _, _ = classify_element(feat)
    assert etype == "noisy"
    flags = segment_flags(feat, etype)
    assert flags["bird_like"] is False
    assert flags["cluck_like"] is False
    seg = {"type": etype, "duration_ms": feat["duration_ms"], "features": feat, "flags": flags}
    assert score_states([seg], 2.0)["winning"] == "other"


def test_low_dominant_rough_bird_call_is_cluck():
    feat = {
        "duration_ms": 380,
        "dominant_hz": 2240,
        "flatness": 0.18,
        "harmonicity": 0.62,
        "fm_span_ratio": 0.55,
        "vhigh_ratio": 0.03,
        "bird_band_ratio": 0.68,
        "low_band_ratio": 0.28,
        "rel_db": 0.0,
        "onset_count": 1,
        "am_depth_db": 4,
        "am_rate_hz": 5,
        "rise_ratio": 0.2,
    }
    etype, _, _ = classify_element(feat)
    flags = segment_flags(feat, etype, chirp_like=True)
    assert flags["bird_like"] is True
    assert flags["cluck_like"] is True
    assert flags["chirp_like"] is True
    assert segment_flags(dict(feat, flatness=0.06), etype, chirp_like=False)["bird_like"] is False


def test_human_sibilant_is_not_cluck():
    feat = {
        "duration_ms": 334,
        "dominant_hz": 3854,
        "flatness": 0.33,
        "harmonicity": 0.29,
        "fm_span_ratio": 0.92,
        "vhigh_ratio": 0.06,
        "bird_band_ratio": 0.56,
        "low_band_ratio": 0.38,
        "rel_db": 0.0,
        "onset_count": 2,
        "am_depth_db": 5,
        "am_rate_hz": 5,
        "rise_ratio": 0.2,
    }
    etype, _, _ = classify_element(feat)
    assert etype == "noisy"
    flags = segment_flags(feat, etype)
    assert flags["bird_like"] is False
    assert flags["cluck_like"] is False
    seg = {"type": etype, "duration_ms": feat["duration_ms"], "features": feat, "flags": flags}
    assert score_states([seg], 2.0)["winning"] == "other"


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


def test_low_frequency_sound_is_not_budgie_chatter():
    t = _t(0.4)
    # 模拟人声基频/低共振峰：400~800Hz 组成的一串音节
    parts = []
    for f0 in (400, 600, 500, 700, 450, 650):
        env = np.hanning(int(SR * 0.25))
        parts.append(0.4 * np.sin(2 * np.pi * f0 * _t(0.25)) * env)
        parts.append(np.zeros(int(SR * 0.08)))
    x = np.concatenate(parts).astype(np.float32)
    result = analyze_recording(x, SR, window_s=4.0)
    assert result["n_segments"] >= 3
    assert all(seg["type"] == "other" for seg in result["segments"])
    assert result["summary"]["state"] == "other"
    json.dumps(result)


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


def test_live_analyzer_catches_soft_call_above_noise():
    sr = 44100
    rng = np.random.default_rng(4)
    noise = 0.003 * rng.standard_normal(int(sr * 5)).astype(np.float32)
    live = LiveAnalyzer(sr=sr, silence_ms=350.0)
    for i in range(0, noise.size, 1024):
        live.push(noise[i : i + 1024])

    t = np.arange(int(sr * 2.0)) / sr
    x = (0.003 * rng.standard_normal(t.size)).astype(np.float32)
    start = int(sr * 0.8)
    d = 0.18
    tt = np.arange(int(sr * d)) / sr
    inst = 2300 + 800 * np.sin(np.pi * tt / d)
    chirp = 0.02 * np.sin(2 * np.pi * np.cumsum(inst) / sr) * np.hanning(tt.size)
    x[start : start + chirp.size] += chirp.astype(np.float32)

    events = []
    for i in range(0, x.size, 1024):
        ev = live.push(x[i : i + 1024])
        if ev:
            events.append(ev)
    assert len(events) == 1
    assert events[0]["result"]["summary"]["state"] in ("alarm", "begging", "contact", "chatter")


def test_live_analyzer_does_not_cut_ongoing_call_at_max_utterance():
    sr = 16000
    live = LiveAnalyzer(sr=sr, silence_ms=200.0, max_utterance_s=0.5)
    chunk = 512
    silence = np.zeros(chunk * 10, dtype=np.float32)
    tone = (0.35 * np.sin(2 * np.pi * 2500 * np.arange(int(sr * 0.8)) / sr)).astype(np.float32)
    events = []
    for x in (tone, silence):
        for i in range(0, x.size, chunk):
            ev = live.push(x[i : i + chunk])
            if ev:
                events.append(ev)
    assert len(events) == 1
    ev = events[0]
    assert ev["kind"] == "detection"
    assert ev["utterance_end_s"] - ev["utterance_start_s"] >= 0.75


def test_live_analyzer_ignores_silence():
    live = LiveAnalyzer(sr=16000, silence_ms=200.0)
    silence = np.zeros(512, dtype=np.float32)
    for _ in range(30):
        assert live.push(silence) is None


def test_short_broadband_clink_is_not_bird_call():
    rng = np.random.default_rng(2)
    x = np.zeros(int(SR * 1.0), dtype=np.float32)
    burst = 0.4 * rng.standard_normal(int(SR * 0.12)).astype(np.float32)
    start = int(SR * 0.3)
    x[start : start + burst.size] = burst
    result = analyze_recording(x, SR)
    assert result["summary"]["state"] not in ("alarm", "begging", "contact", "chatter", "flap")


def test_synthetic_wing_flutter_is_detected_as_flap():
    from scipy.signal import butter, sosfilt

    rng = np.random.default_rng(3)
    sos = butter(4, [400 / (SR / 2), 5500 / (SR / 2)], btype="band", output="sos")
    t = _t(0.7)
    env = (0.5 + 0.4 * np.sin(2 * np.pi * 12 * t)) ** 2
    noise = sosfilt(sos, rng.standard_normal(t.size))
    x = (noise * env).astype(np.float32)
    flap = analyze_flap(x, SR)
    assert flap["is_flap"] is True
    assert 8 <= flap["features"]["rate_hz"] <= 30
    result = analyze_recording(x, SR)
    assert result["flap"]["is_flap"] is True
    assert result["summary"]["state"] == "flap"
    json.dumps(result)


def test_chirp_overlap_rejects_low_frequency_human_and_collision():
    human = {
        "duration_ms": 139,
        "dominant_hz": 452,
        "flatness": 0.01,
        "harmonicity": 0.86,
        "fm_span_ratio": 0.14,
        "vhigh_ratio": 0.0,
        "bird_band_ratio": 0.03,
        "low_band_ratio": 0.97,
        "rel_db": 3.5,
        "onset_count": 1,
        "am_depth_db": 8.6,
        "am_rate_hz": 7.8,
        "rise_ratio": 0.2,
    }
    etype, _, _ = classify_element(human)
    flags = segment_flags(human, etype, chirp_like=True)
    assert flags["bird_like"] is False
    assert flags["chirp_like"] is False

    collision = {
        "duration_ms": 123,
        "dominant_hz": 3058,
        "flatness": 0.17,
        "harmonicity": 0.77,
        "fm_span_ratio": 0.20,
        "vhigh_ratio": 0.30,
        "bird_band_ratio": 0.68,
        "low_band_ratio": 0.28,
        "rel_db": 1.0,
        "onset_count": 2,
        "am_depth_db": 5.7,
        "am_rate_hz": 8.6,
        "rise_ratio": 0.2,
    }
    etype, _, _ = classify_element(collision)
    assert segment_flags(collision, etype, chirp_like=True)["bird_like"] is False


def test_full_band_support_rejects_low_frequency_harmonics_but_keeps_mixed_call():
    feat = {
        "dominant_hz": 3000.0,
        "flatness": 0.12,
        "harmonicity": 0.45,
        "fm_span_ratio": 0.50,
    }
    # 低频嗡声/人声谐波：原始全频段主频低且谐波性强
    hum = {"dominant_hz": 400.0, "flatness": 0.012}
    assert full_band_supports_bird(feat, hum) is False
    # 同上的纯周期谐波但高频残留的调频不足
    assert full_band_supports_bird(dict(feat, fm_span_ratio=0.2), hum) is False
    # 夹杂鸟叫：原始全频段虽被低频嗡声主导，但仍有宽带/调频支撑
    mixed = {"dominant_hz": 600.0, "flatness": 0.08}
    assert full_band_supports_bird(feat, mixed) is True
    # 原始全频段主频本来就在鸟叫频段，直接放行
    assert full_band_supports_bird(feat, {"dominant_hz": 2800.0, "flatness": 0.01}) is True
    # 极轻/缺少频谱起伏的原始全频段不支持鸟叫
    assert full_band_supports_bird(
        feat, {"dominant_hz": 3122.0, "flatness": 0.2, "peak_db": -40.6, "spectral_flux": 0.47}
    ) is False
    assert full_band_supports_bird(
        feat, {"dominant_hz": 3122.0, "flatness": 0.2, "peak_db": -25.0, "spectral_flux": 0.47}
    ) is False
    # 原始低频但过窄、频谱变化少的谐波人声同样不支持
    assert full_band_supports_bird(
        feat, {"dominant_hz": 517.0, "flatness": 0.044, "peak_db": -26.0, "spectral_flux": 0.9}
    ) is False
    # 高通段本身几乎没有频谱变化
    assert full_band_supports_bird(
        dict(feat, spectral_flux=0.5),
        {"dominant_hz": 2800.0, "flatness": 0.01, "peak_db": -25.0, "spectral_flux": 0.9},
    ) is False
    # 高频稳态窄带音（如电子提示音）不算鸟叫
    assert full_band_supports_bird(
        {"dominant_hz": 5190.0, "flatness": 0.034, "harmonicity": 0.81, "fm_span_ratio": 0.03, "spectral_flux": 0.9},
        {"dominant_hz": 5190.0, "flatness": 0.034, "peak_db": -28.0, "spectral_flux": 0.86},
    ) is False


def test_chirp_spectrum_rejects_quiet_static_or_out_of_band_calls():
    # 337 附近持续颤音的极轻背景残留：频谱几乎不变且音量很低
    quiet = {
        "duration_ms": 290,
        "dominant_hz": 3122,
        "flatness": 0.209,
        "harmonicity": 0.919,
        "fm_span_ratio": 1.028,
        "vhigh_ratio": 0.006,
        "bird_band_ratio": 0.089,
        "low_band_ratio": 0.904,
        "spectral_flux": 0.49,
        "rel_db": 5.0,
        "onset_count": 2,
        "am_depth_db": 6.7,
        "am_rate_hz": 21.1,
        "rise_ratio": 0.6,
    }
    etype, _, _ = classify_element(quiet)
    flags = segment_flags(quiet, etype, chirp_like=True)
    assert flags["bird_like"] is False and flags["chirp_like"] is False

    # 5kHz 以上稳态窄带声不应走低频背景兜底规则
    high_tone = {
        "duration_ms": 73,
        "dominant_hz": 5190,
        "flatness": 0.033,
        "harmonicity": 0.965,
        "fm_span_ratio": 0.854,
        "vhigh_ratio": 0.001,
        "bird_band_ratio": 0.063,
        "low_band_ratio": 0.936,
        "spectral_flux": 0.758,
        "rel_db": 1.1,
        "onset_count": 1,
        "am_depth_db": 4.3,
        "am_rate_hz": 31.3,
        "rise_ratio": 0.0,
    }
    etype, _, _ = classify_element(high_tone)
    flags = segment_flags(high_tone, etype, chirp_like=True)
    assert flags["bird_like"] is False and flags["chirp_like"] is False


def test_wide_noisy_call_with_high_vhigh_is_kept_but_sharp_collision_rejected():
    noisy_call = {
        "duration_ms": 102,
        "dominant_hz": 2821,
        "flatness": 0.256,
        "harmonicity": 0.33,
        "fm_span_ratio": 0.684,
        "vhigh_ratio": 0.195,
        "bird_band_ratio": 0.878,
        "low_band_ratio": 0.02,
        "spectral_flux": 0.95,
        "rel_db": 0.0,
        "onset_count": 1,
        "am_depth_db": 6.0,
        "am_rate_hz": 12.0,
        "rise_ratio": 0.2,
    }
    etype, _, _ = classify_element(noisy_call)
    flags = segment_flags(noisy_call, etype, chirp_like=True)
    assert flags["bird_like"] is True and flags["chirp_like"] is True

    sharp = dict(noisy_call, dominant_hz=3058, flatness=0.17, harmonicity=0.77, vhigh_ratio=0.30, fm_span_ratio=0.20)
    etype, _, _ = classify_element(sharp)
    assert segment_flags(sharp, etype, chirp_like=True)["bird_like"] is False


def test_low_frequency_tone_with_weak_high_residual_is_not_bird():
    t = _t(1.2)
    x = (0.3 * np.sin(2 * np.pi * 400 * t)).astype(np.float32)
    start = int(SR * 0.5)
    tt = _t(0.15)
    burst = 0.03 * np.sin(2 * np.pi * 3000 * tt) * np.hanning(tt.size)
    x[start : start + burst.size] += burst.astype(np.float32)
    result = analyze_recording(x, SR)
    assert result["summary"]["state"] == "other"
    synthetic = [s for s in result["segments"] if "full_band_features" in s]
    assert synthetic
    assert all(s["full_band_features"]["dominant_hz"] < 1500 for s in synthetic)


def test_periodic_broadband_collision_is_not_flap():
    from scipy.signal import butter, sosfilt

    rng = np.random.default_rng(7)
    t = _t(0.75)
    sos = butter(4, [700 / (SR / 2), 4500 / (SR / 2)], btype="band", output="sos")
    env = (0.15 + 0.85 * np.maximum(0, np.sin(2 * np.pi * 9.8 * t)) ** 3)
    noise = sosfilt(sos, rng.standard_normal(t.size))
    hsos = butter(4, [6500 / (SR / 2), 10500 / (SR / 2)], btype="band", output="sos")
    x = (noise * env + 0.6 * sosfilt(hsos, rng.standard_normal(t.size)) * env).astype(np.float32)
    flap = analyze_flap(x, SR)
    assert flap["features"]["vhigh_ratio"] > 0.16
    assert flap["is_flap"] is False


def test_reference_similarity_matches_labeled_alarm_and_flap():
    alarm_ref = next(ref for ref in REFERENCES if ref["kind"] == "alarm")
    alarm_match = match_references(alarm_ref["descriptor"])
    assert alarm_match["alarm_similarity"] == 1.0
    assert alarm_match["matched_state"] == "alarm"

    flap_ref = next(ref for ref in REFERENCES if ref["kind"] == "flap")
    flap_match = match_references(flap_ref["descriptor"])
    assert flap_match["flap_similarity"] == 1.0
    assert flap_match["matched_state"] == "flap"
    assert match_references(None)["matched_state"] is None


def test_flap_candidate_requires_reference_or_extreme_periodic_flutter():
    candidate = {"is_flap": True, "features": {"peaks": 5, "peak_med": 5.0, "interval_cv": 0.4, "depth_db": 12.0}}
    assert flap_match_ok(candidate, {"flap_similarity": FLAP_SIM_THRESHOLD}) is True
    assert flap_match_ok(candidate, {"flap_similarity": 0.2}) is False
    synthetic = {
        "is_flap": True,
        "features": {"peaks": 9, "peak_med": 41.0, "interval_cv": 0.06, "depth_db": 34.0},
    }
    assert flap_match_ok(synthetic, {"flap_similarity": 0.05}) is True


def test_summary_overrides_alarm_reference_match():
    flap = {"is_flap": True, "score": 0.75, "reason": "疑似扑动", "features": {}}
    reference = {
        "alarm_similarity": 1.0,
        "flap_similarity": 0.05,
        "matched_state": "alarm",
    }
    summary = _summary([], 1.0, flap, reference)
    assert summary["state"] == "alarm"
    assert summary["scores"]["alarm"] == 1.0
    assert "警觉/警报声参考相似度 100%" in summary["explanation"]
    assert summary["scores"]["flap"] == 0.75
