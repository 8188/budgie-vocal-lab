from __future__ import annotations

import json
import os
import re
import threading
import wave
from datetime import datetime

from analysis.classify import RECORDABLE_STATES
from analysis.prelabel import AUTO_LABEL_THRESHOLD, build_prelabel

CLIP_ID_RE = re.compile(r"^[0-9A-Za-z_\-]+$")
CLIP_LABELS = ("bird", "budgie", "other_bird", "not_bird")
MIN_CLIP_S = 1.0
MAX_CLIP_S = 3.0
MIN_REAL_S = 0.3
POST_PAD_S = 0.45
PRE_PAD_S = 0.2
MAX_NOTE_LEN = 500


def slice_clip_pcm(
    buf: bytes,
    sr: int,
    utterance_s: float,
    min_s: float = MIN_CLIP_S,
    max_s: float = MAX_CLIP_S,
    post_pad_s: float = POST_PAD_S,
    pre_pad_s: float = PRE_PAD_S,
) -> bytes | None:
    """从最近的单声道 int16 PCM 缓冲中截取 1~3 秒鸟叫片段，保留发声前后少量留白。"""
    total_frames = len(buf) // 2
    if total_frames <= 0:
        return None
    target_s = max(utterance_s + pre_pad_s + post_pad_s, min_s)
    target_s = min(target_s, max_s)
    frames = min(total_frames, int(target_s * sr))
    if frames < int(MIN_REAL_S * sr):
        return None
    start = total_frames - frames
    return buf[start * 2 : total_frames * 2]


class ClipStore:
    """把检测到的鸟叫片段保存为 WAV，并在 index.json 中维护索引与占用空间。"""

    def __init__(self, directory: str):
        self.directory = directory
        os.makedirs(directory, exist_ok=True)
        self._lock = threading.Lock()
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
            if isinstance(name, str) and os.path.exists(os.path.join(self.directory, name)):
                clips.append(meta)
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
        with self._lock:
            clip_id = self._new_id(now, state)
            filename = f"{clip_id}.wav"
            path = os.path.join(self.directory, filename)
            tmp = path + ".tmp"
            with wave.open(tmp, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(int(sr))
                w.writeframes(pcm)
            os.replace(tmp, path)
            prelabel = build_prelabel(
                summary,
                result.get("segments") or [],
                result.get("flap"),
            )
            auto_label = None
            if prelabel["prelabel_label"] and prelabel["prelabel_confidence"] >= AUTO_LABEL_THRESHOLD:
                if not prelabel["prelabel_uncertain"]:
                    auto_label = prelabel["prelabel_label"]
            meta = {
                "id": clip_id,
                "file": filename,
                "ts": now.isoformat(timespec="seconds"),
                "state": state,
                "state_label": summary.get("state_label", state),
                "confidence": summary.get("state_confidence"),
                "duration_s": round(len(pcm) / 2 / sr, 2),
                "size_bytes": os.path.getsize(path),
                "sample_rate": int(sr),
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

    def summary(self, limit: int = 40) -> dict:
        with self._lock:
            clips = [dict(c) for c in self._clips]
        for clip in clips:
            clip.setdefault("manual_label", None)
            clip.setdefault("manual_label_source", None)
            clip.setdefault("note", None)
        count = len(clips)
        total_bytes = sum(int(c.get("size_bytes", 0)) for c in clips)
        clips.reverse()
        if limit > 0:
            clips = clips[:limit]
        return {
            "clips": clips,
            "count": count,
            "total_bytes": total_bytes,
        }
