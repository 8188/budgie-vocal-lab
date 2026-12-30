from __future__ import annotations

import json
import os
import re
import threading
import wave
from datetime import datetime
from math import gcd

import numpy as np
from scipy.signal import resample_poly

from analysis.classify import RECORDABLE_STATES
from analysis.prelabel import AUTO_LABEL_THRESHOLD, build_prelabel
from audio_storage import libsndfile_available, write_flac
from quiet_hours import to_cn

CLIP_ID_RE = re.compile(r"^[0-9A-Za-z_\-]+$")
CLIP_LABELS = ("bird", "budgie", "other_bird", "not_bird")
MIN_CLIP_S = 1.0
MAX_CLIP_S = 3.0
MIN_REAL_S = 0.3
POST_PAD_S = 0.45
PRE_PAD_S = 0.2
MAX_NOTE_LEN = 500
RECORDING_SR = 22050


def clip_mime_type(path: str) -> str:
    return "audio/flac" if path.lower().endswith(".flac") else "audio/wav"


def resample_pcm16(pcm: bytes, sr: int, target_sr: int = RECORDING_SR) -> tuple[bytes, int]:
    if sr <= target_sr:
        return pcm, int(sr)
    x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32)
    if x.size == 0:
        return b"", int(target_sr)
    g = gcd(int(sr), int(target_sr))
    y = resample_poly(x, int(target_sr) // g, int(sr) // g)
    y = np.clip(np.rint(y), -32768, 32767).astype("<i2")
    return y.tobytes(), int(target_sr)


def _merge_focus_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []
    intervals.sort()
    merged = [intervals[0]]
    for start, end in intervals[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e + 0.12:
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))
    return merged


def _clip_focus_intervals(segments: list[dict] | None, utterance_s: float) -> list[tuple[float, float]]:
    if not segments or utterance_s <= 0:
        return []
    intervals: list[tuple[float, float]] = []
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        if seg.get("type") in ("other", "click"):
            continue
        try:
            start = max(0.0, float(seg.get("start_ms", 0.0)) / 1000.0)
            end = min(utterance_s, float(seg.get("end_ms", 0.0)) / 1000.0)
        except (TypeError, ValueError):
            continue
        if end - start >= 0.02:
            intervals.append((start, end))
    return _merge_focus_intervals(intervals)


def _pick_focus_window(
    focus: list[tuple[float, float]],
    target_s: float,
    pre_pad_s: float,
    post_pad_s: float,
) -> float:
    span_start = focus[0][0]
    span_end = focus[-1][1]
    span_s = span_end - span_start
    if span_s + pre_pad_s + post_pad_s <= target_s + 1e-6:
        extra = max(0.0, target_s - span_s - pre_pad_s - post_pad_s)
        return span_start - pre_pad_s - extra / 2.0
    candidates = {max(0.0, span_end - post_pad_s - target_s)}
    mid = (span_start + span_end) / 2.0
    for start, end in focus:
        candidates.add(max(0.0, start - pre_pad_s))
        candidates.add(max(0.0, end - target_s + post_pad_s))
        candidates.add(max(0.0, (start + end) / 2.0 - target_s / 2.0))
    best_start = 0.0
    best_key = None
    for start in sorted(candidates):
        end = start + target_s
        covered = sum(max(0.0, min(end, e) - max(start, s)) for s, e in focus)
        key = (-round(covered, 4), abs(start + target_s / 2.0 - mid), start)
        if best_key is None or key < best_key:
            best_key = key
            best_start = start
    return best_start


def slice_clip_pcm(
    buf: bytes,
    sr: int,
    utterance_s: float,
    min_s: float = MIN_CLIP_S,
    max_s: float = MAX_CLIP_S,
    post_pad_s: float = POST_PAD_S,
    pre_pad_s: float = PRE_PAD_S,
    segments: list[dict] | None = None,
) -> bytes | None:
    """从最近 PCM 缓冲中截取 1~3 秒片段；有检测片段时以鸟叫段为中心，避免长事件只截到尾部静音。"""
    total_frames = len(buf) // 2
    if total_frames <= 0:
        return None
    utterance_s = max(0.0, float(utterance_s))
    focus = _clip_focus_intervals(segments, utterance_s)
    if focus:
        span_s = focus[-1][1] - focus[0][0]
        target_s = max(span_s + pre_pad_s + post_pad_s, min_s)
        target_s = min(target_s, max_s)
        frames = min(total_frames, int(target_s * sr))
        if frames < int(MIN_REAL_S * sr):
            return None
        utt_start_frame = total_frames - int(round(utterance_s * sr))
        desired_start_s = _pick_focus_window(focus, target_s, pre_pad_s, post_pad_s)
        start = utt_start_frame + int(round(desired_start_s * sr))
        start = max(0, min(total_frames - frames, start))
        return buf[start * 2 : (start + frames) * 2]
    target_s = max(utterance_s + pre_pad_s + post_pad_s, min_s)
    target_s = min(target_s, max_s)
    frames = min(total_frames, int(target_s * sr))
    if frames < int(MIN_REAL_S * sr):
        return None
    start = total_frames - frames
    return buf[start * 2 : total_frames * 2]


class ClipStore:
    """把检测到的鸟叫片段保存为 FLAC（无编码器时降级 WAV），并在 index.json 中维护索引与占用空间。"""

    def __init__(self, directory: str):
        self.directory = directory
        os.makedirs(directory, exist_ok=True)
        self._lock = threading.Lock()
        self._use_flac = libsndfile_available()
        self._index_path = os.path.join(directory, "index.json")
        self._clips = self._load_index()

    def _load_index(self) -> list[dict]:
        if not os.path.exists(self._index_path):
            return []
        try:
            with open(self._index_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return []
        items = data.get("clips", []) if isinstance(data, dict) else []
        clips = []
        for meta in items:
            if not isinstance(meta, dict):
                continue
            name = meta.get("file")
            if not isinstance(name, str):
                continue
            full = os.path.join(self.directory, os.path.basename(name))
            try:
                if os.path.isfile(full) and os.path.getsize(full) > 0:
                    clips.append(meta)
            except OSError:
                continue
        return clips

    def _save_index(self) -> None:
        tmp = self._index_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"clips": self._clips}, f, ensure_ascii=False)
        os.replace(tmp, self._index_path)

    def _new_id(self, now: datetime, state: str) -> str:
        base = f"{now.strftime('%Y%m%d_%H%M%S_%f')}_{state}"
        clip_id = base
        n = 1
        existing = {c.get("id") for c in self._clips}
        while clip_id in existing:
            clip_id = f"{base}_{n}"
            n += 1
        return clip_id

    def save_pcm16(self, pcm: bytes, sr: int, event: dict, now: datetime | None = None) -> dict | None:
        if not pcm or len(pcm) < int(MIN_REAL_S * sr) * 2:
            return None
        result = event.get("result", {})
        summary = result.get("summary", {})
        state = summary.get("state", "other")
        if state not in RECORDABLE_STATES:
            return None
        now = now or datetime.now()
        save_pcm, save_sr = resample_pcm16(pcm, int(sr))
        with self._lock:
            clip_id = self._new_id(now, state)
            ext = ".flac" if self._use_flac else ".wav"
            filename = f"{clip_id}{ext}"
            path = os.path.join(self.directory, filename)
            tmp = path + ".tmp"
            try:
                if self._use_flac:
                    write_flac(tmp, save_pcm, save_sr)
                else:
                    with wave.open(tmp, "wb") as w:
                        w.setnchannels(1)
                        w.setsampwidth(2)
                        w.setframerate(save_sr)
                        w.writeframes(save_pcm)
                if not os.path.exists(tmp) or os.path.getsize(tmp) <= 0:
                    raise OSError("录音文件写入为空")
                if not self._use_flac:
                    with wave.open(tmp, "rb") as w:
                        if w.getnframes() <= 0:
                            raise OSError("录音文件无有效音频帧")
                os.replace(tmp, path)
            except Exception:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            prelabel = build_prelabel(
                summary,
                result.get("segments") or [],
                result.get("flap"),
                result.get("reference"),
            )
            auto_label = None
            if prelabel["prelabel_label"] == "budgie" and prelabel["prelabel_confidence"] >= AUTO_LABEL_THRESHOLD:
                if not prelabel["prelabel_uncertain"]:
                    auto_label = "budgie"
            meta = {
                "id": clip_id,
                "file": filename,
                "ts": now.isoformat(timespec="seconds"),
                "state": state,
                "state_label": summary.get("state_label", state),
                "confidence": summary.get("state_confidence"),
                "duration_s": round(len(save_pcm) / 2 / save_sr, 2),
                "size_bytes": os.path.getsize(path),
                "sample_rate": int(save_sr),
                "format": "flac" if self._use_flac else "wav",
                "utterance_s": round(
                    max(0.0, float(event.get("utterance_end_s", 0.0)) - float(event.get("utterance_start_s", 0.0))),
                    2,
                ),
                "manual_label": auto_label,
                "manual_label_source": "prelabel" if auto_label else None,
                "note": None,
                **prelabel,
            }
            self._clips.append(meta)
            self._save_index()
            return dict(meta)

    def mark(self, clip_id: str, label: str | None) -> dict | None:
        if label in (None, ""):
            label = None
        elif label not in CLIP_LABELS:
            raise ValueError("label 只能是 budgie、other_bird、not_bird、bird 或 null")
        if not isinstance(clip_id, str) or not CLIP_ID_RE.match(clip_id):
            return None
        with self._lock:
            for meta in self._clips:
                if meta.get("id") == clip_id:
                    meta["manual_label"] = label
                    meta["manual_label_source"] = "user" if label else None
                    self._save_index()
                    return dict(meta)
        return None

    def set_note(self, clip_id: str, note: str | None) -> dict | None:
        if not isinstance(clip_id, str) or not CLIP_ID_RE.match(clip_id):
            return None
        if note is None:
            note = ""
        if not isinstance(note, str):
            raise ValueError("注释应为文本")
        cleaned = note.strip()
        if len(cleaned) > MAX_NOTE_LEN:
            raise ValueError(f"注释最多 {MAX_NOTE_LEN} 个字")
        with self._lock:
            for meta in self._clips:
                if meta.get("id") == clip_id:
                    meta["note"] = cleaned or None
                    self._save_index()
                    return dict(meta)
        return None

    def delete_many(self, clip_ids: list[str]) -> list[str]:
        wanted = {cid for cid in clip_ids if isinstance(cid, str) and CLIP_ID_RE.match(cid)}
        if not wanted:
            return []
        removed = []
        with self._lock:
            keep = []
            for meta in self._clips:
                if meta.get("id") in wanted:
                    filename = os.path.basename(meta.get("file", ""))
                    if filename:
                        try:
                            os.remove(os.path.join(self.directory, filename))
                        except OSError:
                            pass
                    removed.append(meta["id"])
                else:
                    keep.append(meta)
            if removed:
                self._clips = keep
                self._save_index()
        return removed

    def get(self, clip_id: str) -> tuple[dict, str] | None:
        if not CLIP_ID_RE.match(clip_id):
            return None
        with self._lock:
            for meta in self._clips:
                if meta.get("id") == clip_id:
                    path = os.path.join(self.directory, meta["file"])
                    if os.path.exists(path):
                        return dict(meta), path
        return None

    def summary(self, limit: int = 40, now: datetime | None = None) -> dict:
        with self._lock:
            clips = [dict(c) for c in self._clips]
        for clip in clips:
            clip.setdefault("manual_label", None)
            clip.setdefault("manual_label_source", None)
            clip.setdefault("note", None)
        count = len(clips)
        today = to_cn(now).date().isoformat()
        today_count = sum(1 for c in clips if str(c.get("ts") or "")[:10] == today)
        total_bytes = sum(int(c.get("size_bytes", 0)) for c in clips)
        clips.reverse()
        if limit > 0:
            clips = clips[:limit]
        return {
            "clips": clips,
            "count": count,
            "today_count": today_count,
            "total_bytes": total_bytes,
        }
