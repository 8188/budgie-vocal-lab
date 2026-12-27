"""高通瞬态鸣叫检测：从持续低频/人声/视频背景中找出短促、带调频的鸟叫。

虎皮鹦鹉叫声能量主要在 1.2~6kHz，持续时间多为数十到数百毫秒，且在频域上形成
一条或数条清晰的窄带扫频；手机视频人声的谐波通常横向铺开、低频占比高，碰撞声
则多为宽而短的竖向脉冲。这里先做 1.2kHz 高通，再用高时间分辨率的 STFT 找相对
背景明显抬升的窄带爆发，并用频谱对比度、平坦度、中位主频等特征筛选。
"""

from __future__ import annotations

import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.signal import butter, sosfilt, stft

HP_HZ = 1200.0
BAND_MAX_HZ = 6000.0
NPERSEG = 512
HOP = 64
NFFT = 1024
GAP_MS = 25.0
MIN_MS = 35.0


def highpass_audio(x: np.ndarray, sr: int) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    if x.size == 0 or sr <= 0:
        return x
    cutoff = min(HP_HZ, 0.45 * sr)
    if cutoff <= 1.0:
        return x
    sos = butter(4, cutoff / (sr / 2.0), btype="high", output="sos")
    return sosfilt(sos, x)


def _bursts_at_threshold(
    f: np.ndarray,
    t: np.ndarray,
    P: np.ndarray,
    db_s: np.ndarray,
    db: np.ndarray,
    fe: np.ndarray,
    floor: float,
    hop_s: float,
    thr_rel: float,
) -> list[dict]:
    active = fe > floor + thr_rel
    idx = np.flatnonzero(active)
    if idx.size == 0:
        return []
    max_gap = int(round(GAP_MS / 1000.0 / hop_s))
    runs: list[tuple[int, int]] = []
    start = int(idx[0])
    prev = int(idx[0])
    for raw_i in idx[1:]:
        i = int(raw_i)
        if i - prev <= max_gap:
            prev = i
        else:
            runs.append((start, prev))
            start = prev = i
    runs.append((start, prev))

    out: list[dict] = []
    for a, b in runs:
        if a >= t.size:
            continue
        t0 = float(t[a])
        dur_s = (b - a + 1) * hop_s
        dur_ms = dur_s * 1000.0
        if dur_ms < MIN_MS:
            continue
        peak_bins = np.argmax(db_s[:, a : b + 1], axis=0)
        freqs = f[peak_bins]
        resid_db = float(fe[a : b + 1].mean() - floor)
        avg_power = P[:, a : b + 1].mean(axis=1) + 1e-12
        flat = float(np.exp(np.mean(np.log(avg_power))) / np.mean(avg_power))
        db_peak = float(np.mean(np.max(db_s[:, a : b + 1], axis=0)))
        med_db = float(np.mean(np.median(db[:, a : b + 1], axis=0)))
        contrast = db_peak - med_db
        fmed = float(np.median(freqs))
        fspan = float(freqs.max() - freqs.min())
        out.append(
            {
                "start_ms": round(t0 * 1000.0, 1),
                "end_ms": round((t0 + dur_s) * 1000.0, 1),
                "duration_ms": round(dur_ms, 1),
                "fmed": round(fmed, 0),
                "fspan": round(fspan, 0),
                "flatness": round(flat, 3),
                "contrast": round(contrast, 1),
                "resid_db": round(resid_db, 1),
            }
        )
    return out


def _rule_a(b: dict) -> bool:
    if not (
        40.0 <= b["duration_ms"] <= 450.0
        and b["contrast"] >= 17.0
        and b["resid_db"] >= 7.0
        and b["fmed"] >= 2300.0
    ):
        return False
    if b["duration_ms"] <= 90.0:
        return b["flatness"] <= 0.24 and b["contrast"] >= 19.0 and b["resid_db"] >= 8.0
    return b["flatness"] <= 0.45 or (b["flatness"] <= 0.52 and b["resid_db"] >= 12.0)


def _rule_b(b: dict) -> bool:
    return (
        85.0 <= b["duration_ms"] <= 450.0
        and b["flatness"] <= 0.48
        and b["contrast"] >= 17.0
        and b["resid_db"] >= 9.0
        and b["fspan"] >= 2000.0
        and b["fmed"] >= 2300.0
    )


def _rule_c(b: dict) -> bool:
    return (
        50.0 <= b["duration_ms"] <= 90.0
        and b["flatness"] <= 0.26
        and b["contrast"] >= 19.5
        and b["resid_db"] >= 9.0
        and b["fspan"] >= 1200.0
        and b["fmed"] >= 2300.0
    )


def detect_chirp_bursts(x: np.ndarray, sr: int, filtered: np.ndarray | None = None) -> list[dict]:
    """返回经过筛选的鸟叫爆发区间（毫秒）及特征，按时间排序。"""
    x = np.asarray(x, dtype=np.float64)
    if x.size < NPERSEG or sr <= 0:
        return []
    max_hz = min(BAND_MAX_HZ, 0.48 * sr)
    if max_hz <= HP_HZ + 100.0:
        return []
    y = filtered if filtered is not None else highpass_audio(x, sr)
    f, t, Z = stft(
        y,
        fs=sr,
        window="hann",
        nperseg=NPERSEG,
        noverlap=NPERSEG - HOP,
        nfft=NFFT,
        boundary=None,
        padded=False,
    )
    S = np.abs(Z)
    mask = (f >= HP_HZ) & (f <= max_hz)
    if not mask.any():
        return []
    f = f[mask]
    S = S[mask]
    P = S**2
    fe = 10.0 * np.log10(P.sum(axis=0) + 1e-12)
    floor = float(np.percentile(fe, 20))
    hop_s = HOP / float(sr)
    db = 20.0 * np.log10(S + 1e-7)
    db_s = uniform_filter1d(db, size=5, axis=0, mode="nearest")

    candidates: list[dict] = []
    for b in _bursts_at_threshold(f, t, P, db_s, db, fe, floor, hop_s, 10.0):
        if _rule_a(b):
            candidates.append(b)
    for b in _bursts_at_threshold(f, t, P, db_s, db, fe, floor, hop_s, 8.0):
        if _rule_b(b) or _rule_c(b):
            candidates.append(b)

    candidates.sort(key=lambda b: b["start_ms"])
    deduped: list[dict] = []
    for b in candidates:
        if deduped and abs(b["start_ms"] - deduped[-1]["start_ms"]) < 30.0:
            continue
        deduped.append(b)
    return deduped
