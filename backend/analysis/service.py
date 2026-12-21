"""录音级与流式分析服务。"""

from __future__ import annotations

import numpy as np

from .audio import decode_wav
from .classify import (
    DISCLAIMER,
    ELEMENT_TYPES,
    STATE_DESC,
    STATE_LABELS,
    classify_element,
    explain_state,
    score_states,
    segment_flags,
)
from .features import extract_features
from .segment import SegmentParams, segment


def _analyze_segments(x: np.ndarray, sr: int, params: SegmentParams) -> tuple[list[dict], float]:
    segs = segment(x, sr, params)
    if not segs:
        return [], 0.0
    rms_db = [10.0 * np.log10(np.mean(x[s.start : s.end].astype(np.float64) ** 2) + 1e-12) for s in segs]
    ref_peak_db = max(rms_db)
    out: list[dict] = []
    for i, s in enumerate(segs):
        feat = extract_features(x[s.start : s.end], sr, ref_peak_db)
        etype, conf, reason = classify_element(feat)
        feat["type"] = etype
        flags = segment_flags(feat, etype)
        out.append(
            {
                "id": i + 1,
                "start_ms": round(s.start_ms, 1),
                "end_ms": round(s.end_ms, 1),
                "duration_ms": round(s.duration_ms, 1),
                "type": etype,
                "type_label": ELEMENT_TYPES[etype]["label"],
                "type_confidence": conf,
                "type_reason": reason,
                "flags": flags,
                "features": feat,
            }
        )
    return out, ref_peak_db


def _pick_state(scores: dict) -> tuple[str, float]:
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top_state, top = ranked[0]
    second = ranked[1][1]
    conf = 0.35 + 0.55 * (top - second) + 0.15 * top
    return top_state, round(max(0.3, min(0.85, conf)), 2)


def _summary(segments: list[dict], duration_s: float) -> dict:
    res = score_states(segments, duration_s)
    state, conf = _pick_state(res["scores"])
    types = {}
    for s in segments:
        types[s["type"]] = types.get(s["type"], 0) + 1
    return {
        "state": state,
        "state_label": STATE_LABELS[state],
        "state_confidence": conf,
        "state_desc": STATE_DESC[state],
        "scores": res["scores"],
        "explanation": explain_state(state, segments, duration_s),
        "type_counts": types,
    }


def analyze_recording(
    x: np.ndarray,
    sr: int,
    params: SegmentParams = SegmentParams(),
    window_s: float = 4.0,
    hop_s: float = 2.0,
) -> dict:
    x = np.asarray(x, dtype=np.float32)
    duration_s = x.size / sr if sr else 0.0
    segments, _ = _analyze_segments(x, sr, params)

    windows: list[dict] = []
    if segments:
        if duration_s <= window_s:
            starts = [0.0]
        else:
            starts = [float(t) for t in np.arange(0.0, duration_s - window_s + 1e-6, hop_s)]
            if duration_s - window_s - starts[-1] >= hop_s / 2:
                starts.append(float(duration_s - window_s))
        for w_start in starts:
            w_end = float(min(duration_s, w_start + window_s))
            inside = [
                s for s in segments if s["end_ms"] > w_start * 1000.0 and s["start_ms"] < w_end * 1000.0
            ]
            res = score_states(inside, w_end - w_start)
            state, conf = _pick_state(res["scores"])
            windows.append(
                {
                    "start_ms": round(w_start * 1000.0, 1),
                    "end_ms": round(w_end * 1000.0, 1),
                    "state": state,
                    "state_label": STATE_LABELS[state],
                    "confidence": conf,
                    "scores": res["scores"],
                }
            )

    summary = _summary(segments, duration_s)
    public_segments = [
        {k: v for k, v in s.items() if k != "flags"} for s in segments
    ]
    return {
        "duration_s": round(duration_s, 2),
        "sample_rate": sr,
        "n_segments": len(segments),
        "segments": public_segments,
        "windows": windows,
        "summary": summary,
        "disclaimer": DISCLAIMER,
    }


def analyze_wav_bytes(data: bytes) -> dict:
    x, sr = decode_wav(data)
    return analyze_recording(x, sr)


class LiveAnalyzer:
    """流式累积 PCM，静音超过阈值时对整段发声做一次分析并返回事件。"""

    def __init__(self, sr: int = 48000, silence_ms: float = 350.0, max_utterance_s: float = 8.0):
        self.sr = sr
        self.silence_ms = silence_ms
        self.max_samples = int(max_utterance_s * sr)
        self.params = SegmentParams()
        self.reset()

    def reset(self):
        self._buf = np.zeros(0, dtype=np.float32)
        self._in_utterance = False
        self._silence_ms = 0.0
        self._utter_start_s = 0.0
        self._elapsed_s = 0.0
        self._noise_db = -55.0

    def _threshold(self) -> float:
        return max(self._noise_db + 12.0, -52.0)

    def push_pcm16(self, data: bytes) -> dict | None:
        pcm = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
        return self.push(pcm)

    def push(self, chunk: np.ndarray) -> dict | None:
        if chunk.size == 0:
            return None
        chunk_ms = chunk.size * 1000.0 / self.sr
        chunk_db = float(10.0 * np.log10(np.mean(chunk.astype(np.float64) ** 2) + 1e-12))
        threshold = self._threshold()

        if chunk_db < self._noise_db:
            self._noise_db += 0.15 * (chunk_db - self._noise_db)
        else:
            self._noise_db += 0.003 * (chunk_db - self._noise_db)

        event = None
        if chunk_db > threshold:
            if not self._in_utterance:
                self._in_utterance = True
                self._utter_start_s = self._elapsed_s
                self._buf = np.zeros(0, dtype=np.float32)
            self._silence_ms = 0.0
            self._buf = np.concatenate([self._buf, chunk])
            if self._buf.size >= self.max_samples:
                event = self._finalize()
        elif self._in_utterance:
            self._silence_ms += chunk_ms
            self._buf = np.concatenate([self._buf, chunk])
            if self._silence_ms >= self.silence_ms:
                event = self._finalize()

        self._elapsed_s += chunk_ms / 1000.0
        return event

    def _finalize(self) -> dict | None:
        buf = self._buf
        start_s = self._utter_start_s
        self._in_utterance = False
        self._silence_ms = 0.0
        self._buf = np.zeros(0, dtype=np.float32)
        if buf.size < int(0.05 * self.sr):
            return None
        result = analyze_recording(buf, self.sr, window_s=max(4.0, buf.size / self.sr))
        if result["n_segments"] == 0:
            return None
        return {
            "kind": "detection",
            "utterance_start_s": round(start_s, 2),
            "utterance_end_s": round(start_s + buf.size / self.sr, 2),
            "result": result,
        }
