"""单个叫声片段的声学特征提取（纯 numpy/scipy，不依赖 librosa/torch）。"""

from __future__ import annotations

import numpy as np
from scipy.ndimage import uniform_filter1d

BAND_LOW_HZ = 300.0
BAND_HIGH_HZ = 10000.0
WIN_SAMPLES = 256
HOP_SAMPLES = 128
NFFT = 1024


def _frames(x: np.ndarray, win: int, hop: int) -> np.ndarray:
    if x.size < win:
        x = np.pad(x, (0, win - x.size))
    n = 1 + (x.size - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    return x[idx]


def _autocorr_harmonicity(x: np.ndarray, sr: int) -> float:
    if x.size < 32:
        return 0.0
    seg = x.astype(np.float64) - x.mean()
    n = 1 << int(np.ceil(np.log2(2 * seg.size)))
    spec = np.fft.rfft(seg, n)
    ac = np.fft.irfft(spec * np.conj(spec), n)[: seg.size]
    if ac[0] <= 1e-12:
        return 0.0
    ac = ac / ac[0]
    min_lag = max(1, int(sr / 4500))
    max_lag = min(seg.size - 1, int(sr / 300))
    if max_lag <= min_lag:
        return 0.0
    return float(np.clip(ac[min_lag : max_lag + 1].max(), 0.0, 1.0))


def extract_features(x: np.ndarray, sr: int, ref_peak_db: float | None = None) -> dict:
    """x 为单声道 float32 片段。返回可直接 JSON 序列化的特征字典。"""
    eps = 1e-12
    duration_ms = x.size * 1000.0 / sr
    frames = _frames(x.astype(np.float64), WIN_SAMPLES, HOP_SAMPLES)
    windowed = frames * np.hanning(WIN_SAMPLES)[None, :]
    power = np.abs(np.fft.rfft(windowed, NFFT)) ** 2  # (frames, bins)
    freqs = np.fft.rfftfreq(NFFT, 1.0 / sr)

    band = (freqs >= BAND_LOW_HZ) & (freqs <= BAND_HIGH_HZ)
    freqs_b = freqs[band]
    spec_frames = power[:, band]

    avg_raw = spec_frames.mean(axis=0)
    avg_all = power.mean(axis=0)
    total_all = float(avg_all.sum()) + eps

    def band_ratio(lo: float, hi: float) -> float:
        mask = (freqs >= lo) & (freqs < hi)
        return float(avg_all[mask].sum() / total_all)

    sub_ratio = band_ratio(0.0, 300.0)
    low_ratio = band_ratio(300.0, 1000.0)
    mid_ratio = band_ratio(1000.0, 3000.0)
    high_ratio = band_ratio(3000.0, 6000.0)
    vhigh_ratio = band_ratio(6000.0, 12000.0)
    bird_band_ratio = mid_ratio + high_ratio

    smooth_bins = 5
    avg_smooth = uniform_filter1d(avg_raw, size=smooth_bins, mode="nearest")
    total = float(avg_raw.sum()) + eps

    peak_bin = int(np.argmax(avg_smooth))
    dominant_hz = float(freqs_b[peak_bin])
    lo, hi = max(0, peak_bin - 2), min(avg_raw.size, peak_bin + 3)
    peak_ratio = float(avg_raw[lo:hi].sum() / total)

    centroid_hz = float((avg_raw * freqs_b).sum() / total)
    bandwidth_hz = float(np.sqrt((avg_raw * (freqs_b - centroid_hz) ** 2).sum() / total))
    cum = np.cumsum(avg_raw)
    rolloff_hz = float(freqs_b[min(avg_raw.size - 1, int(np.searchsorted(cum, 0.85 * cum[-1])))])

    p = avg_raw + eps
    flatness = float(np.exp(np.mean(np.log(p))) / np.mean(p))

    # 逐帧主频，衡量频率调制幅度
    frame_energy = spec_frames.sum(axis=1)
    strong = frame_energy > 0.1 * frame_energy.max() if frame_energy.size else np.array([], dtype=bool)
    frame_peaks = freqs_b[np.argmax(uniform_filter1d(spec_frames, size=smooth_bins, axis=1, mode="nearest"), axis=1)]
    if strong.sum() >= 2:
        med = float(np.median(frame_peaks[strong]))
        p10, p90 = np.percentile(frame_peaks[strong], [10, 90])
        fm_span_ratio = float((p90 - p10) / (med + eps))
    else:
        fm_span_ratio = 0.0

    # 逐帧频谱形态：真实鸟叫在发声帧里能量集中在移动的窄带主峰，撞击/人声/手机声更平坦或弥散
    active = frame_energy > 0.1 * frame_energy.max() if frame_energy.size else np.array([], dtype=bool)
    if active.any():
        active_spec = spec_frames[active]
        active_tot = active_spec.sum(axis=1) + eps
        frame_p = active_spec + eps
        frame_flat = np.exp(np.mean(np.log(frame_p), axis=1)) / np.mean(frame_p, axis=1)
        frame_flat_p25 = float(np.percentile(frame_flat, 25))
        frame_flat_med = float(np.median(frame_flat))
        active_smooth = uniform_filter1d(active_spec, size=smooth_bins, axis=1, mode="nearest")
        active_peak_hz = freqs_b[np.argmax(active_smooth, axis=1)]
        conc_mask = (freqs_b[None, :] >= active_peak_hz[:, None] * 0.9) & (
            freqs_b[None, :] <= active_peak_hz[:, None] * 1.1
        )
        frame_conc15 = float(np.mean((active_spec * conc_mask).sum(axis=1) / active_tot))
    else:
        frame_flat_p25 = 0.0
        frame_flat_med = 0.0
        frame_conc15 = 0.0

    # 频谱变化速度（复音/短语倾向）
    norm_frames = spec_frames / (spec_frames.sum(axis=1, keepdims=True) + eps)
    spectral_flux = float(np.abs(np.diff(norm_frames, axis=0)).sum(axis=1).mean()) if norm_frames.shape[0] > 1 else 0.0

    # 包络与调幅
    frame_power = np.mean(frames**2, axis=1)
    env_db = 10.0 * np.log10(frame_power + eps)
    peak_db = float(env_db.max())
    mean_db = float(env_db.mean())
    rel_db = float(peak_db - ref_peak_db) if ref_peak_db is not None else 0.0
    rise_ratio = float(np.argmax(env_db) / (env_db.size - 1)) if env_db.size > 1 else 0.5
    am_depth_db = float(np.percentile(env_db, 90) - np.percentile(env_db, 10))

    hop_s = HOP_SAMPLES / sr
    am_rate_hz = 0.0
    if env_db.size >= 8:
        env_lin = 10.0 ** (env_db / 20.0)
        t = np.arange(env_lin.size) * hop_s
        env_detrend = env_lin - np.polyval(np.polyfit(t, env_lin, 1), t)
        env_spec = np.abs(np.fft.rfft(env_detrend * np.hanning(env_lin.size)))
        am_freqs = np.fft.rfftfreq(env_lin.size, hop_s)
        am_band = (am_freqs >= 4.0) & (am_freqs <= 45.0)
        if am_band.any() and env_spec[am_band].max() > 0:
            am_rate_hz = float(am_freqs[am_band][np.argmax(env_spec[am_band])])

    # 包络峰个数：平滑后高于峰值 -6dB 的连续段数量，过滤稳态音的微小抖动
    onset_count = 1
    if env_db.size >= 3:
        env_smooth = uniform_filter1d(env_db, size=3, mode="nearest")
        above = env_smooth >= (float(env_smooth.max()) - 6.0)
        padded = np.concatenate(([0], above.astype(np.int8), [0]))
        edges = np.flatnonzero(np.diff(padded))
        onset_count = max(1, int(edges.size // 2))

    return {
        "duration_ms": round(duration_ms, 1),
        "peak_db": round(peak_db, 1),
        "rel_db": round(rel_db, 1),
        "mean_db": round(mean_db, 1),
        "dominant_hz": round(dominant_hz, 0),
        "centroid_hz": round(centroid_hz, 0),
        "sub_ratio": round(sub_ratio, 3),
        "low_ratio": round(low_ratio, 3),
        "mid_ratio": round(mid_ratio, 3),
        "high_ratio": round(high_ratio, 3),
        "vhigh_ratio": round(vhigh_ratio, 3),
        "bird_band_ratio": round(bird_band_ratio, 3),
        "low_band_ratio": round(sub_ratio + low_ratio, 3),
        "bandwidth_hz": round(bandwidth_hz, 0),
        "rolloff_hz": round(rolloff_hz, 0),
        "flatness": round(flatness, 4),
        "peak_ratio": round(peak_ratio, 3),
        "harmonicity": round(_autocorr_harmonicity(x, sr), 3),
        "fm_span_ratio": round(fm_span_ratio, 3),
        "frame_flat_p25": round(frame_flat_p25, 4),
        "frame_flat_med": round(frame_flat_med, 4),
        "frame_conc15": round(frame_conc15, 3),
        "spectral_flux": round(spectral_flux, 3),
        "rise_ratio": round(rise_ratio, 2),
        "am_depth_db": round(am_depth_db, 1),
        "am_rate_hz": round(am_rate_hz, 1),
        "onset_count": int(onset_count),
    }
