"""录音级与流式分析服务。"""

from __future__ import annotations

import numpy as np

from .audio import ANALYSIS_SR, decode_wav, resample
from .classify import (
    DISCLAIMER,
    ELEMENT_TYPES,
    STATE_DESC,
    STATE_LABELS,
    classify_element,
    explain_state,
    full_band_supports_bird,
    score_states,
    segment_flags,
)
from .chirp import detect_chirp_bursts, highpass_audio
from .features import extract_features
from .flap import analyze_flap
from .reference import (
    empty_reference_result,
    extract_descriptor,
    flap_match_ok,
    match_references,
)
from .segment import SegmentParams, segment


def _overlap_ms(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def _covered_ms(intervals: list[tuple[float, float]]) -> float:
    if not intervals:
        return 0.0
    intervals.sort()
    total = 0.0
    cur_s, cur_e = intervals[0]
    for s, e in intervals[1:]:
        if s <= cur_e:
            cur_e = max(cur_e, e)
        else:
            total += cur_e - cur_s
            cur_s, cur_e = s, e
    return total + cur_e - cur_s


def _segment_dict(
    index: int,
    start_ms: float,
    end_ms: float,
    duration_ms: float,
    etype: str,
    conf: float,
    reason: str,
    flags: dict,
    feat: dict,
) -> dict:
    return {
        "id": index,
        "start_ms": round(start_ms, 1),
        "end_ms": round(end_ms, 1),
        "duration_ms": round(duration_ms, 1),
        "type": etype,
        "type_label": ELEMENT_TYPES[etype]["label"],
        "type_confidence": conf,
        "type_reason": reason,
        "flags": flags,
        "features": feat,
    }


def _analyze_segments(x: np.ndarray, sr: int, params: SegmentParams) -> tuple[list[dict], float]:
    segs = segment(x, sr, params)
    rms_db = [10.0 * np.log10(np.mean(x[s.start : s.end].astype(np.float64) ** 2) + 1e-12) for s in segs]
    ref_peak_db = max(rms_db) if rms_db else 0.0

    entries: list[dict] = []
    for s in segs:
        feat = extract_features(x[s.start : s.end], sr, ref_peak_db)
        etype, conf, reason = classify_element(feat)
        feat["type"] = etype
        legacy_flags = segment_flags(feat, etype)
        entries.append(
            {
                **{k: v for k, v in _segment_dict(0, s.start_ms, s.end_ms, s.duration_ms, etype, conf, reason, legacy_flags, feat).items() if k != "id"},
                "_legacy_bird": bool(legacy_flags["bird_like"]),
            }
        )

    filtered = highpass_audio(x, sr)
    bursts = detect_chirp_bursts(x, sr, filtered)
    synthetic_entries: list[dict] = []
    for b in bursts:
        bs = max(0.0, float(b["start_ms"]))
        be = float(b["end_ms"])
        if be - bs < 10.0:
            continue
        cover_intervals: list[tuple[float, float]] = []
        for e in entries:
            if e.get("_legacy_bird") and _overlap_ms(e["start_ms"], e["end_ms"], bs, be) > 0.0:
                cover_intervals.append((max(bs, e["start_ms"]), min(be, e["end_ms"])))
        covered = _covered_ms(cover_intervals)
        if covered >= 0.65 * (be - bs):
            continue
        i0 = max(0, int(round(bs * sr / 1000.0)))
        i1 = min(x.size, int(round(be * sr / 1000.0)))
        if i1 - i0 < 16:
            continue
        region = filtered[i0:i1].astype(np.float32)
        feat = extract_features(region, sr, None)
        orig_feat = extract_features(x[i0:i1].astype(np.float32), sr, None)
        etype, conf, reason = classify_element(feat)
        feat["type"] = etype
        flags = segment_flags(feat, etype, chirp_like=True, synthetic=True)
        if not full_band_supports_bird(feat, orig_feat):
            flags = {k: False for k in flags}
        full_band = {
            k: round(float(orig_feat[k]), 4) if k != "dominant_hz" else round(float(orig_feat[k]), 0)
            for k in (
                "dominant_hz",
                "flatness",
                "harmonicity",
                "fm_span_ratio",
                "bird_band_ratio",
                "low_band_ratio",
                "vhigh_ratio",
                "spectral_flux",
                "peak_db",
            )
            if k in orig_feat
        }
        synthetic_entries.append(
            {
                **{
                    k: v
                    for k, v in _segment_dict(0, bs, be, be - bs, etype, conf, reason, flags, feat).items()
                    if k != "id"
                },
                "full_band_features": full_band,
                "_synthetic": True,
            }
        )

    for e in entries:
        chirp_overlap = any(_overlap_ms(e["start_ms"], e["end_ms"], b["start_ms"], b["end_ms"]) >= 20.0 for b in bursts)
        e["flags"] = segment_flags(e["features"], e["type"], chirp_like=chirp_overlap)
        e.pop("_legacy_bird", None)

    all_entries = entries + synthetic_entries
    all_entries.sort(key=lambda e: (e["start_ms"], 0 if e.get("_synthetic") else 1))
    out = []
    for i, e in enumerate(all_entries):
        e.pop("_synthetic", None)
        seg = _segment_dict(
            i + 1,
            e["start_ms"],
            e["end_ms"],
            e["duration_ms"],
            e["type"],
            e["type_confidence"],
            e["type_reason"],
            e["flags"],
            e["features"],
        )
        if "full_band_features" in e:
            seg["full_band_features"] = e["full_band_features"]
        out.append(seg)
    return out, ref_peak_db


def _pick_state(scores: dict) -> tuple[str, float]:
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top_state, top = ranked[0]
    second = ranked[1][1]
    conf = 0.35 + 0.55 * (top - second) + 0.15 * top
    return top_state, round(max(0.3, min(0.85, conf)), 2)


def _summary(
    segments: list[dict],
    duration_s: float,
    flap: dict | None = None,
    reference: dict | None = None,
) -> dict:
    res = score_states(segments, duration_s)
    state, conf = _pick_state(res["scores"])
    flap = flap or {}
    reference = reference or empty_reference_result()
    scores = dict(res["scores"])
    scores["flap"] = flap.get("score", 0.0) if flap.get("is_flap") else 0.0
    if reference.get("matched_state") == "alarm":
        alarm_sim = float(reference.get("alarm_similarity") or 0.0)
        state = "alarm"
        scores["alarm"] = round(max(float(scores.get("alarm") or 0.0), alarm_sim), 3)
        conf = round(max(conf, min(0.85, 0.60 + 0.35 * alarm_sim)), 2)
        explanation = (
            f"与已标注的警觉/警报声参考相似度 {alarm_sim:.0%}，"
            "按警觉/警报声计入鸟叫。"
        )
    elif flap.get("is_flap") and state not in ("alarm", "begging", "contact", "chatter"):
        state = "flap"
        conf = round(float(flap.get("score", 0.6)), 2)
        flap_sim = float(reference.get("flap_similarity") or 0.0)
        explanation = (
            f"{flap.get('reason', '呈规律重复的宽带扑动声')}，"
            f"与已标注的扑翅声参考相似度 {flap_sim:.0%}，不计入鸟叫次数。"
        )
    else:
        explanation = explain_state(state, segments, duration_s)
    types = {}
    for s in segments:
        types[s["type"]] = types.get(s["type"], 0) + 1
    return {
        "state": state,
        "state_label": STATE_LABELS[state],
        "state_confidence": conf,
        "state_desc": STATE_DESC[state],
        "scores": scores,
        "explanation": explanation,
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
    flap = analyze_flap(x, sr)
    descriptor = extract_descriptor(x, sr)
    reference = match_references(descriptor)
    if flap.get("is_flap") and not flap_match_ok(flap, reference):
        flap = {
            **flap,
            "is_flap": False,
            "score": 0.0,
            "reason": (
                "扑翅候选与已标注扑翅参考相似度不足"
                f"（{float(reference.get('flap_similarity') or 0.0):.0%}）"
            ),
        }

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

    summary = _summary(segments, duration_s, flap, reference)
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
        "flap": flap,
        "reference": reference,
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
        # 连续环境声一直触发时按上限切段；额外留 1 秒余量，避免把跨边界的短促叫声截断
        self.hard_max_samples = int((max_utterance_s + max(1.0, silence_ms / 1000.0)) * sr)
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
        return max(self._noise_db + 8.0, -54.0)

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
            if self._buf.size >= self.hard_max_samples:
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
        end_s = start_s + buf.size / self.sr
        analysis_buf = buf if self.sr == ANALYSIS_SR else resample(buf, self.sr, ANALYSIS_SR)
        result = analyze_recording(
            analysis_buf, ANALYSIS_SR, window_s=max(4.0, analysis_buf.size / ANALYSIS_SR)
        )
        if result["n_segments"] == 0 and not result.get("flap", {}).get("is_flap"):
            return None
        return {
            "kind": "detection",
            "utterance_start_s": round(start_s, 2),
            "utterance_end_s": round(end_s, 2),
            "result": result,
        }
