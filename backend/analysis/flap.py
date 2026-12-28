"""扑翅/振翅声检测：寻找规律重复的宽带扑动包络。

翅膀扑腾通常表现为 8~30Hz 的周期性气流/羽毛摩擦声，频谱较宽而谐波弱；
与音调明确的鸟叫、单次器皿碰撞以及人声有明显区别。
持续低频环境嗡声会盖住包络起伏，因此先用 800Hz 高通滤掉低频再分析。
"""

from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.ndimage import uniform_filter1d
from scipy.signal import butter, find_peaks, sosfilt

from .features import extract_features


def _envelope(y: np.ndarray, sr: int) -> tuple[np.ndarray, float]:
    win = max(1, int(round(0.005 * sr)))
    hop = max(1, int(round(0.0025 * sr)))
    if y.size < win:
        y = np.pad(y, (0, win - y.size))
    frames = sliding_window_view(y, win)[::hop]
    env = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    return env, hop / sr


def analyze_flap(x: np.ndarray, sr: int) -> dict:
    x = np.asarray(x, dtype=np.float64)
    empty = {
        "is_flap": False,
        "score": 0.0,
        "reason": "片段过短",
        "features": {},
    }
    if x.size < int(0.15 * sr):
        return empty

    sos = butter(4, min(800.0, 0.45 * sr) / (sr / 2), btype="high", output="sos")
    y = sosfilt(sos, x)

    env, hop_s = _envelope(y, sr)
    env_db = 20.0 * np.log10(env + 1e-12)
    peak_db = float(env_db.max())
    floor_db = float(np.percentile(env_db, 10))
    threshold = max(floor_db + 10.0, peak_db - 25.0)
    active_idx = np.flatnonzero(env_db > threshold)
    if active_idx.size < 8:
        return {**empty, "reason": "没有持续的活跃声段"}

    first, last = int(active_idx[0]), int(active_idx[-1]) + 1
    active_s = (last - first) * hop_s
    seg = env[first:last]
    seg_db = env_db[first:last]
    depth_db = float(np.percentile(seg_db, 90) - np.percentile(seg_db, 10))

    t = np.arange(seg.size) * hop_s
    if seg.size < 8:
        return {**empty, "features": {"active_s": round(active_s, 2)}}
    detrend = seg - np.polyval(np.polyfit(t, seg, 1), t)
    env_spec = np.abs(np.fft.rfft(detrend * np.hanning(seg.size)))
    mod_freqs = np.fft.rfftfreq(seg.size, hop_s)
    band = (mod_freqs >= 8.0) & (mod_freqs <= 45.0)
    if not band.any():
        return {**empty, "features": {"active_s": round(active_s, 2)}}
    band_spec = env_spec[band]
    band_freqs = mod_freqs[band]
    peak_pos = int(np.argmax(band_spec))
    rate_hz = float(band_freqs[peak_pos])
    peak_med = float(band_spec[peak_pos] / (np.median(band_spec) + 1e-12))

    smooth = uniform_filter1d(seg, size=3, mode="nearest")
    low = float(smooth.min())
    amp = float(smooth.max() - low)
    if amp > 1e-9:
        peaks, _ = find_peaks(
            smooth,
            distance=max(1, int(round(0.02 / hop_s))),
            prominence=0.08 * amp,
            height=low + 0.15 * amp,
        )
    else:
        peaks = np.array([], dtype=int)
    peak_count = int(peaks.size)
    if peak_count >= 2:
        intervals = np.diff(peaks) * hop_s
        cv = float(np.std(intervals) / (np.mean(intervals) + 1e-12))
    else:
        cv = 9.99

    start = int(first * hop_s * sr)
    end = min(x.size, int(last * hop_s * sr) + int(0.005 * sr))
    region = y[start:end].astype(np.float32)
    f = extract_features(region, sr)
    dom = f["dominant_hz"]
    flat = f["flatness"]
    harm = f["harmonicity"]
    vhigh = f.get("vhigh_ratio", 0.0)

    full = extract_features(x.astype(np.float32), sr)
    broadband_context = (
        float(full.get("flatness", 1.0)) >= 0.11
        or float(full.get("dominant_hz", 0.0)) >= 800.0
    )

    common = {
        "duration": 0.08 <= active_s <= 3.0,
        "rate": 8.0 <= rate_hz <= 45.0,
        "peaks": peak_count >= 3,
        "regular": cv <= 1.10,
        "contrast": peak_med >= 1.30,
        "depth": depth_db >= 4.0,
        "broadband": broadband_context,
    }
    # 较长的持续扑动：扑动频率慢（8~13Hz）、起伏深、频谱偏宽带
    long_flutter = {
        **common,
        "long_duration": active_s >= 0.45,
        "strong_depth": depth_db >= 8.0,
        "flap_rate": rate_hz <= 13.0,
        "clear_peaks": peak_med >= 1.40,
        "flatness": flat >= 0.07 and flat <= 0.45,
        "low_harmonic": harm <= 0.60,
        "dominant": 2400.0 <= dom <= 4500.0,
        "bird_band": f.get("bird_band_ratio", 0.0) >= 0.78,
        "vhigh": vhigh <= 0.16,
    }
    # 很短的扑翅/夹杂在叫声里的几下扑动，起伏不深但颤音节奏更明显
    short_flutter = {
        **common,
        "short_duration": active_s <= 0.26,
        "flap_rate": rate_hz >= 9.0,
        "flatness": flat >= 0.15 and flat <= 0.45,
        "mid_harmonic": harm >= 0.52 and harm <= 0.65,
        "dominant": 2800.0 <= dom <= 4500.0,
        "bird_band": f.get("bird_band_ratio", 0.0) >= 0.78,
        "vhigh": vhigh <= 0.16,
    }
    # 高声/低音调背景下更粗糙、更快的扑动，谐波弱、频谱很宽，但节奏和起伏仍规律
    noisy_flutter = {
        **common,
        "long_duration": active_s >= 0.45,
        "strong_depth": depth_db >= 8.0,
        "fast_rate": 13.0 <= rate_hz <= 45.0,
        "regular": cv <= 0.80,
        "clear_peaks": peak_med >= 1.80,
        "noisy_flatness": 0.35 <= flat <= 0.75,
        "low_harmonic": harm <= 0.40,
        "dominant": 2400.0 <= dom <= 4500.0,
        "bird_band": f.get("bird_band_ratio", 0.0) >= 0.70,
        "vhigh": vhigh <= 0.22,
    }
    is_long = all(long_flutter.values())
    is_short = all(short_flutter.values())
    is_noisy = all(noisy_flutter.values())
    is_flap = is_long or is_short or is_noisy

    if is_flap:
        quality = (
            0.5
            + 0.25 * min(1.0, max(0.0, (peak_count - 3) / 6.0))
            + 0.15 * min(1.0, max(0.0, (peak_med - 1.3) / 6.0))
            + 0.1 * max(0.0, 1.0 - cv / 1.10)
        )
        score = round(float(np.clip(quality, 0.5, 0.85)), 2)
        reason = (
            f"高通后包络呈规律扑动：{rate_hz:.1f}Hz、{peak_count} 个峰、"
            f"间隔波动 {cv:.2f}，主频 {dom:.0f}Hz、谐波性 {harm:.2f}"
        )
    else:
        score = 0.0
        failed = sorted(
            {name for name, ok in long_flutter.items() if not ok}
            | {name for name, ok in short_flutter.items() if not ok}
            | {name for name, ok in noisy_flutter.items() if not ok}
        )
        reason = f"不符合扑翅声特征（未通过：{', '.join(failed)}）"

    features = {
        "active_s": round(active_s, 2),
        "rate_hz": round(rate_hz, 1),
        "peaks": peak_count,
        "interval_cv": round(cv, 2),
        "peak_med": round(peak_med, 2),
        "depth_db": round(depth_db, 1),
        "dominant_hz": round(float(dom), 0),
        "flatness": round(float(flat), 3),
        "harmonicity": round(float(harm), 3),
        "bird_band_ratio": round(float(f.get("bird_band_ratio", 0.0)), 3),
        "low_band_ratio": round(float(f.get("low_band_ratio", 0.0)), 3),
        "vhigh_ratio": round(float(vhigh), 3),
    }
    return {"is_flap": is_flap, "score": score, "reason": reason, "features": features}
