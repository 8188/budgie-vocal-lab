"""基于 RMS 包络的叫声事件切分（参考 civond/budgie_audio_segmentation 的思路）。"""

from dataclasses import dataclass

import numpy as np
from scipy.ndimage import uniform_filter1d


@dataclass
class Segment:
    start: int
    end: int
    start_ms: float
    end_ms: float

    @property
    def duration_ms(self) -> float:
        return self.end_ms - self.start_ms


@dataclass
class SegmentParams:
    frame_ms: float = 5.0
    hop_ms: float = 1.0
    merge_gap_ms: float = 25.0
    min_dur_ms: float = 12.0
    max_dur_ms: float = 8000.0
    rel_threshold_db: float = 12.0
    peak_drop_db: float = 32.0
    abs_floor_db: float = -60.0


def rms_envelope_db(x: np.ndarray, sr: int, frame_ms: float = 5.0, hop_ms: float = 1.0) -> tuple[np.ndarray, int]:
    """返回逐帧能量(dBFS)与帧采样间隔。"""
    win = max(1, int(sr * frame_ms / 1000))
    hop = max(1, int(sr * hop_ms / 1000))
    power = uniform_filter1d(x.astype(np.float64) ** 2, size=win, mode="nearest")
    env = power[::hop]
    return 10.0 * np.log10(env + 1e-12), hop


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    padded = np.concatenate(([0], mask.astype(np.int8), [0]))
    edges = np.flatnonzero(np.diff(padded))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist()))


def segment(x: np.ndarray, sr: int, params: SegmentParams = SegmentParams()) -> list[Segment]:
    if x.size == 0:
        return []
    env_db, hop = rms_envelope_db(x, sr, params.frame_ms, params.hop_ms)
    noise_db = float(np.percentile(env_db, 10))
    peak_db = float(np.percentile(env_db, 99.5))
    threshold = max(noise_db + params.rel_threshold_db, peak_db - params.peak_drop_db, params.abs_floor_db)

    runs = _runs(env_db > threshold)
    merged: list[list[int]] = []
    gap_frames = params.merge_gap_ms / params.hop_ms
    for s, e in runs:
        if merged and s - merged[-1][1] <= gap_frames:
            merged[-1][1] = e
        else:
            merged.append([s, e])

    segs: list[Segment] = []
    n = x.size
    max_len = int(params.max_dur_ms * sr / 1000)
    for s, e in merged:
        start = max(0, s * hop - hop)
        end = min(n, e * hop + hop)
        if end - start > max_len:
            end = start + max_len
        if (end - start) * 1000.0 / sr < params.min_dur_ms:
            continue
        segs.append(Segment(start, end, start * 1000.0 / sr, end * 1000.0 / sr))
    return segs
