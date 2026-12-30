"""已标注参考叫声相似度。

从人工标注并加注释的典型录音中提取紧凑的声学描述，供后续录音计算相似度：
- 警觉/警报声参考：2026-12-30 10:31“警觉声或索求声”标注；
- 扑翅/振翅参考：2026-12-27 19:27“鸟叫+扑翅”、2026-12-29 10:44“鸟叫伴随扑翅”
  以及 2026-12-29 11:43 的扑翅片段标注。
"""

from __future__ import annotations

import math

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.ndimage import uniform_filter1d
from scipy.signal import butter, find_peaks, sosfilt, spectrogram

from .features import extract_features

ALARM_SIM_THRESHOLD = 0.90
FLAP_SIM_THRESHOLD = 0.45
ALARM_MARGIN_OVER_FLAP = 0.15

_BANDS = (
    (800.0, 1500.0),
    (1500.0, 2200.0),
    (2200.0, 3000.0),
    (3000.0, 3800.0),
    (3800.0, 4600.0),
    (4600.0, 5600.0),
    (5600.0, 7000.0),
    (7000.0, 9000.0),
)

# 由同一 extract_descriptor() 在参考录音上提取得到，避免依赖运行时录音文件。
REFERENCES = [
    {
        "kind": "alarm",
        "kind_label": "警觉/警报",
        "label": "警觉/警报声参考",
        "source": "2026-12-30 10:31 标注“警觉声或索求声”",
        "descriptor": {
            "band_r": [0.252849, 0.178359, 0.248222, 0.055994, 0.042857, 0.101503, 0.035512, 0.039015],
            "cent": 2978.578956,
            "dom": 2476.0,
            "flat": 0.4473,
            "harm": 0.174,
            "bb": 0.814,
            "low": 0.088,
            "vh": 0.098,
            "rate": 4.287798,
            "peak_med": 8.384222,
            "depth": 13.387403,
            "cv": 0.022727,
            "active_s": 0.46644,
            "peaks": 3,
            "peak_density": 6.431697,
            "frac_pk10": 0.235294,
            "frac_pk15": 0.57754,
            "p90p50": 10.305082,
        },
    },
    {
        "kind": "flap",
        "kind_label": "扑翅/振翅",
        "label": "扑翅/振翅参考",
        "source": "2026-12-27 19:27 标注“鸟叫+扑翅”",
        "descriptor": {
            "band_r": [0.090174, 0.106168, 0.21394, 0.245385, 0.029951, 0.052192, 0.0671, 0.086128],
            "cent": 4033.964823,
            "dom": 3144.0,
            "flat": 0.6426,
            "harm": 0.227,
            "bb": 0.739,
            "low": 0.052,
            "vh": 0.209,
            "rate": 17.43083,
            "peak_med": 3.045507,
            "depth": 11.944118,
            "cv": 0.451379,
            "active_s": 0.688435,
            "peaks": 11,
            "peak_density": 15.978261,
            "frac_pk10": 0.431159,
            "frac_pk15": 0.818841,
            "p90p50": 6.762658,
        },
    },
    {
        "kind": "flap",
        "kind_label": "扑翅/振翅",
        "label": "扑翅/振翅参考",
        "source": "2026-12-29 10:44 标注“鸟叫伴随扑翅”",
        "descriptor": {
            "band_r": [0.055129, 0.049872, 0.152816, 0.429052, 0.168945, 0.024989, 0.034421, 0.041582],
            "cent": 3705.3191,
            "dom": 2993.0,
            "flat": 0.3858,
            "harm": 0.399,
            "bb": 0.867,
            "low": 0.028,
            "vh": 0.105,
            "rate": 4.730491,
            "peak_med": 3.811011,
            "depth": 17.47067,
            "cv": 0.869577,
            "active_s": 0.845578,
            "peaks": 9,
            "peak_density": 10.643604,
            "frac_pk10": 0.227139,
            "frac_pk15": 0.418879,
            "p90p50": 12.043949,
        },
    },
    {
        "kind": "flap",
        "kind_label": "扑翅/振翅",
        "label": "扑翅/振翅参考",
        "source": "2026-12-29 11:43 扑翅片段标注",
        "descriptor": {
            "band_r": [0.003069, 0.032312, 0.177061, 0.563051, 0.109315, 0.034124, 0.062476, 0.010339],
            "cent": 3572.941953,
            "dom": 3036.0,
            "flat": 0.1653,
            "harm": 0.608,
            "bb": 0.946,
            "low": 0.002,
            "vh": 0.052,
            "rate": 5.206612,
            "peak_med": 5.296028,
            "depth": 13.105531,
            "cv": 0.280201,
            "active_s": 0.192063,
            "peaks": 5,
            "peak_density": 26.033058,
            "frac_pk10": 0.74026,
            "frac_pk15": 0.896104,
            "p90p50": 2.964388,
        },
    },
]


def extract_descriptor(x: np.ndarray, sr: int) -> dict | None:
    """提取与参考模板比较用的高通活跃段描述；过短或无声返回 None。"""
    x = np.asarray(x, dtype=np.float64)
    if x.size < int(0.05 * sr):
        return None
    sos = butter(4, min(800.0, 0.45 * sr) / (sr / 2), btype="high", output="sos")
    y = sosfilt(sos, x)

    win = max(1, int(round(0.005 * sr)))
    hop = max(1, int(round(0.0025 * sr)))
    if y.size < win:
        y = np.pad(y, (0, win - y.size))
    frames = sliding_window_view(y, win)[::hop]
    env = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    env_db = 20.0 * np.log10(env + 1e-12)
    peak_db = float(env_db.max())
    floor_db = float(np.percentile(env_db, 10))
    active = np.flatnonzero(env_db > max(floor_db + 10.0, peak_db - 25.0))
    if active.size < 8:
        return None
    first, last = int(active[0]), int(active[-1]) + 1
    seg_db = env_db[first:last]
    active_s = (last - first) * hop / sr
    if active_s <= 0:
        return None
    depth_db = float(np.percentile(seg_db, 90) - np.percentile(seg_db, 10))

    smooth = uniform_filter1d(env[first:last], size=3, mode="nearest")
    low = float(smooth.min())
    amp = float(smooth.max() - low)
    if amp > 1e-9:
        peaks, _ = find_peaks(
            smooth,
            distance=max(1, int(round(0.02 / (hop / sr)))),
            prominence=0.08 * amp,
            height=low + 0.15 * amp,
        )
    else:
        peaks = np.array([], dtype=int)
    peak_count = int(peaks.size)
    if peak_count >= 2:
        intervals = np.diff(peaks) * hop / sr
        cv = float(np.std(intervals) / (np.mean(intervals) + 1e-12))
    else:
        cv = 9.99

    start = int(first * hop)
    end = min(y.size, int(last * hop) + win)
    region = y[start:end].astype(np.float32)
    if region.size < 64:
        return None
    nper = min(512, 2 ** int(np.log2(max(64, region.size // 4))))
    freqs, _, spec = spectrogram(region, sr, nperseg=nper, noverlap=nper // 2)
    power = spec + 1e-12
    total = float(power.sum())
    if total <= 0:
        return None
    band_ratios = [
        float(power[(freqs >= lo) & (freqs < hi)].sum() / total) for lo, hi in _BANDS
    ]
    centroid = float((power.sum(axis=1) * freqs).sum() / total)
    feat = extract_features(region, sr)

    t = np.arange(seg_db.size) * hop / sr
    detrend = seg_db - np.polyval(np.polyfit(t, seg_db, 1), t)
    env_spec = np.abs(np.fft.rfft(detrend * np.hanning(seg_db.size)))
    mod_freqs = np.fft.rfftfreq(seg_db.size, hop / sr)
    band = (mod_freqs >= 4.0) & (mod_freqs <= 45.0)
    if band.any():
        band_spec = env_spec[band]
        band_freqs = mod_freqs[band]
        pos = int(np.argmax(band_spec))
        rate_hz = float(band_freqs[pos])
        peak_med = float(band_spec[pos] / (np.median(band_spec) + 1e-12))
    else:
        rate_hz, peak_med = 0.0, 0.0

    return {
        "band_r": band_ratios,
        "cent": centroid,
        "dom": float(feat.get("dominant_hz", 0.0)),
        "flat": float(feat.get("flatness", 0.0)),
        "harm": float(feat.get("harmonicity", 0.0)),
        "bb": float(feat.get("bird_band_ratio", 0.0)),
        "low": float(feat.get("low_band_ratio", 0.0)),
        "vh": float(feat.get("vhigh_ratio", 0.0)),
        "rate": rate_hz,
        "peak_med": peak_med,
        "depth": depth_db,
        "cv": cv,
        "active_s": active_s,
        "peaks": peak_count,
        "peak_density": peak_count / active_s,
        "frac_pk10": float(np.mean(seg_db > peak_db - 10.0)),
        "frac_pk15": float(np.mean(seg_db > peak_db - 15.0)),
        "p90p50": float(np.percentile(seg_db, 90) - np.percentile(seg_db, 50)),
    }


def _feature_terms(a: dict, b: dict) -> dict[str, tuple[float, float, float, float]]:
    return {
        "dom": (math.log(max(a["dom"], 1.0)), math.log(max(b["dom"], 1.0)), 0.20, 1.0),
        "flat": (a["flat"], b["flat"], 0.12, 1.4),
        "harm": (a["harm"], b["harm"], 0.15, 1.4),
        "bb": (a["bb"], b["bb"], 0.10, 1.0),
        "low": (a["low"], b["low"], 0.06, 0.8),
        "vh": (a["vh"], b["vh"], 0.06, 1.0),
        "cent": (math.log(max(a["cent"], 1.0)), math.log(max(b["cent"], 1.0)), 0.15, 0.8),
        "lrate": (
            math.log(max(a["rate"], 1.0)),
            math.log(max(b["rate"], 1.0)),
            0.40,
            0.8,
        ),
        "lpd": (
            math.log(max(a["peak_density"], 0.5)),
            math.log(max(b["peak_density"], 0.5)),
            0.50,
            0.9,
        ),
        "ldepth": (
            math.log(max(a["depth"], 1.0)),
            math.log(max(b["depth"], 1.0)),
            0.50,
            0.5,
        ),
        "cv": (min(a["cv"], 1.5), min(b["cv"], 1.5), 0.50, 0.4),
        "f10": (a["frac_pk10"], b["frac_pk10"], 0.20, 0.8),
        "f15": (a["frac_pk15"], b["frac_pk15"], 0.20, 0.6),
        "p90": (a["p90p50"], b["p90p50"], 6.0, 0.5),
    }


def descriptor_similarity(a: dict | None, b: dict | None) -> float:
    if not a or not b:
        return 0.0
    try:
        terms = _feature_terms(a, b)
        dist = sum(w * ((x - y) / scale) ** 2 for x, y, scale, w in terms.values())
        weight_sum = sum(w for _, _, _, w in terms.values())
        va = np.asarray(a["band_r"], dtype=np.float64)
        vb = np.asarray(b["band_r"], dtype=np.float64)
        if va.shape != vb.shape or va.size == 0:
            return 0.0
        cos = float(np.dot(va, vb) / (np.linalg.norm(va) * np.linalg.norm(vb) + 1e-12))
        norm_dist = dist / (weight_sum + 1e-12)
        norm_dist = 0.8 * norm_dist + 0.2 * ((1.0 - cos) / 0.05) ** 2
        return round(float(math.exp(-0.5 * norm_dist)), 3)
    except (KeyError, TypeError, ValueError):
        return 0.0


def match_references(descriptor: dict | None) -> dict:
    """返回各参考模板相似度、最佳匹配和按相似度排序的结果列表。"""
    alarm_sim = 0.0
    flap_sim = 0.0
    matches: list[dict] = []
    if descriptor:
        for ref in REFERENCES:
            sim = descriptor_similarity(descriptor, ref["descriptor"])
            matches.append(
                {
                    "kind": ref["kind"],
                    "kind_label": ref["kind_label"],
                    "label": ref["label"],
                    "source": ref["source"],
                    "similarity": sim,
                }
            )
            if ref["kind"] == "alarm":
                alarm_sim = max(alarm_sim, sim)
            elif ref["kind"] == "flap":
                flap_sim = max(flap_sim, sim)
    matches.sort(key=lambda item: item["similarity"], reverse=True)
    if alarm_sim >= ALARM_SIM_THRESHOLD and alarm_sim - flap_sim >= ALARM_MARGIN_OVER_FLAP:
        matched_state = "alarm"
    elif flap_sim >= FLAP_SIM_THRESHOLD and flap_sim >= alarm_sim:
        matched_state = "flap"
    else:
        matched_state = None
    return {
        "matches": matches,
        "alarm_similarity": round(float(alarm_sim), 3),
        "flap_similarity": round(float(flap_sim), 3),
        "matched_state": matched_state,
        "alarm_threshold": ALARM_SIM_THRESHOLD,
        "flap_threshold": FLAP_SIM_THRESHOLD,
    }


def empty_reference_result() -> dict:
    return match_references(None)


def flap_match_ok(flap: dict | None, reference: dict | None) -> bool:
    """扑翅候选需与已标注扑翅参考相似；极强周期扑动保留作为兜底。"""
    if not flap or not flap.get("is_flap"):
        return False
    sim = float((reference or {}).get("flap_similarity") or 0.0)
    if sim >= FLAP_SIM_THRESHOLD:
        return True
    feat = flap.get("features") or {}
    return (
        float(feat.get("peak_med") or 0.0) >= 10.0
        and float(feat.get("interval_cv") or 9.99) <= 0.15
        and float(feat.get("depth_db") or 0.0) >= 20.0
        and int(feat.get("peaks") or 0) >= 6
    )
