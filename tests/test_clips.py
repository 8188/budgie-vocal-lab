import json
import os
import sys
import wave
from datetime import datetime

import pytest
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from clips import (  # noqa: E402
    RECORDING_SR,
    ClipStore,
    clip_mime_type,
    resample_pcm16,
    slice_clip_pcm,
)
from audio_storage import libsndfile_available  # noqa: E402
from analysis import load_audio  # noqa: E402
from analysis.prelabel import build_prelabel  # noqa: E402

SR = 44100


def make_event(state="chatter", confidence=0.82, start=1.0, end=1.8):
    return {
        "utterance_start_s": start,
        "utterance_end_s": end,
        "result": {
            "summary": {
                "state": state,
                "state_label": state,
                "state_confidence": confidence,
            }
        },
    }


def pcm_of(seconds, value=1200):
    frames = int(seconds * SR)
    return b"".join(int(value).to_bytes(2, "little", signed=True) for _ in range(frames))


def test_slice_clip_length_between_1_and_3_seconds():
    buf = pcm_of(5.0)
    clip = slice_clip_pcm(buf, SR, 0.3)
    assert clip is not None
    assert int(1.0 * SR) * 2 <= len(clip) <= int(3.0 * SR) * 2
    assert abs(len(clip) / 2 / SR - 1.0) < 0.02
    assert clip == buf[-len(clip):]

    long_clip = slice_clip_pcm(buf, SR, 6.0)
    assert long_clip is not None
    assert abs(len(long_clip) / 2 / SR - 3.0) < 0.02

    assert slice_clip_pcm(pcm_of(0.1), SR, 0.1) is None
    assert slice_clip_pcm(b"", SR, 1.0) is None


def test_resample_pcm16_halves_sample_rate_and_preserves_level():
    pcm = pcm_of(1.0, value=1000)
    out, sr = resample_pcm16(pcm, 44100)
    assert sr == RECORDING_SR == 22050
    frames = len(out) // 2
    assert frames == 22050
    mid = int.from_bytes(out[(frames // 2) * 2 : (frames // 2) * 2 + 2], "little", signed=True)
    assert abs(mid - 1000) <= 1
    same, same_sr = resample_pcm16(pcm, 16000)
    assert same == pcm and same_sr == 16000


def test_clip_mime_type():
    assert clip_mime_type("a.flac") == "audio/flac"
    assert clip_mime_type("a.FLAC") == "audio/flac"
    assert clip_mime_type("a.wav") == "audio/wav"


def test_clip_store_saves_bird_clips_and_reports_bytes(tmp_path):
    store = ClipStore(str(tmp_path))
    now = datetime(2026, 12, 25, 14, 3, 5)
    clip = store.save_pcm16(pcm_of(1.5), SR, make_event(), now=now)
    assert clip is not None
    assert clip["state"] == "chatter"
    assert clip["duration_s"] == 1.5
    assert clip["sample_rate"] == RECORDING_SR
    assert clip["ts"] == "2026-12-25T14:03:05"
    path = tmp_path / clip["file"]
    assert path.exists()
    if libsndfile_available():
        assert clip["file"].endswith(".flac")
        assert clip["format"] == "flac"
        assert path.read_bytes()[:4] == b"fLaC"
        assert path.stat().st_size < int(1.5 * RECORDING_SR) * 2
    else:
        assert clip["file"].endswith(".wav")
        assert clip["format"] == "wav"
        with wave.open(str(path), "rb") as w:
            assert w.getnchannels() == 1
            assert w.getsampwidth() == 2
            assert w.getframerate() == RECORDING_SR
            assert abs(w.getnframes() / RECORDING_SR - 1.5) < 0.01

    assert store.save_pcm16(pcm_of(1.5), SR, make_event("other"), now=now) is None
    assert store.save_pcm16(pcm_of(1.5), SR, make_event("calm"), now=now) is None

    flap_clip = store.save_pcm16(pcm_of(1.5), SR, make_event("flap"), now=now)
    assert flap_clip is not None and flap_clip["state"] == "flap"

    summary = store.summary()
    assert summary["count"] == 2
    assert summary["today_count"] == 0
    assert len(summary["clips"]) == 2
    assert summary["total_bytes"] == path.stat().st_size + (tmp_path / flap_clip["file"]).stat().st_size

    found = store.get(clip["id"])
    assert found is not None and found[0]["id"] == clip["id"]
    assert store.get("../etc/passwd") is None

    reloaded = ClipStore(str(tmp_path))
    assert reloaded.summary()["count"] == 2
    index = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    assert index["clips"][0]["id"] == clip["id"]


def test_clip_store_summary_counts_today_cn(tmp_path):
    store = ClipStore(str(tmp_path))
    store.save_pcm16(pcm_of(1.2), SR, make_event(), now=datetime(2026, 12, 25, 23, 59, 0))
    store.save_pcm16(pcm_of(1.2), SR, make_event(), now=datetime(2026, 12, 26, 9, 0, 0))
    summary = store.summary(now=datetime(2026, 12, 26, 12, 0, 0))
    assert summary["count"] == 2
    assert summary["today_count"] == 1
    assert store.summary(now=datetime(2026, 12, 27, 0, 1, 0))["today_count"] == 0


def test_load_audio_reads_saved_clip(tmp_path):
    store = ClipStore(str(tmp_path))
    clip = store.save_pcm16(pcm_of(1.5), SR, make_event(), now=datetime(2026, 12, 25, 14, 3, 5))
    assert clip is not None
    x, sr = load_audio(str(tmp_path / clip["file"]))
    assert sr == 22050
    assert x.ndim == 1 and x.dtype == np.float32
    assert abs(x.size / sr - 1.5) < 0.02
    assert np.isfinite(x).all()


def test_clip_store_does_not_auto_delete(tmp_path):
    store = ClipStore(str(tmp_path))
    saved = []
    for i in range(6):
        clip = store.save_pcm16(
            pcm_of(1.0, 1200 + i), SR, make_event(), now=datetime(2026, 12, 25, 14, 0, i)
        )
        saved.append(clip)
    summary = store.summary()
    assert summary["count"] == 6
    assert [c["id"] for c in summary["clips"]] == [c["id"] for c in reversed(saved)]
    assert all((tmp_path / c["file"]).exists() for c in saved)
    assert "max_clips" not in summary and "max_bytes" not in summary


def test_clip_store_marks_and_batch_deletes(tmp_path):
    store = ClipStore(str(tmp_path))
    c1 = store.save_pcm16(pcm_of(1.2, 1200), SR, make_event(), now=datetime(2026, 12, 25, 15, 0, 1))
    c2 = store.save_pcm16(pcm_of(1.2, 1400), SR, make_event(), now=datetime(2026, 12, 25, 15, 0, 2))
    c3 = store.save_pcm16(pcm_of(1.2, 1600), SR, make_event(), now=datetime(2026, 12, 25, 15, 0, 3))

    marked = store.mark(c1["id"], "budgie")
    assert marked is not None and marked["manual_label"] == "budgie"
    assert store.mark(c2["id"], "other_bird")["manual_label"] == "other_bird"
    assert store.mark(c3["id"], "not_bird")["manual_label"] == "not_bird"
    assert store.mark(c1["id"], "bird")["manual_label"] == "bird"
    listed = store.summary(limit=0)["clips"]
    assert [c["id"] for c in listed] == [c3["id"], c2["id"], c1["id"]]
    assert listed[0]["manual_label"] == "not_bird"
    assert listed[1]["manual_label"] == "other_bird"
    assert listed[2]["manual_label"] == "bird"
    with pytest.raises(ValueError):
        store.mark(c2["id"], "maybe")
    assert store.mark("missing_id", "bird") is None
    assert store.mark("../etc/passwd", "bird") is None

    cleared = store.mark(c1["id"], None)
    assert cleared["manual_label"] is None

    deleted = store.delete_many([c2["id"], "missing_id"])
    assert deleted == [c2["id"]]
    assert not (tmp_path / c2["file"]).exists()
    assert (tmp_path / c1["file"]).exists()
    assert store.get(c2["id"]) is None
    assert store.summary(limit=0)["count"] == 2

    reloaded = ClipStore(str(tmp_path))
    ids = [c["id"] for c in reloaded.summary(limit=0)["clips"]]
    assert ids == [c3["id"], c1["id"]]
    assert reloaded.summary(limit=0)["clips"][1]["manual_label"] is None
    assert reloaded.delete_many([c1["id"], c3["id"]]) == [c1["id"], c3["id"]]
    assert ClipStore(str(tmp_path)).summary(limit=0)["count"] == 0


def test_clip_store_notes_persist_and_validate(tmp_path):
    store = ClipStore(str(tmp_path))
    clip = store.save_pcm16(pcm_of(1.2), SR, make_event(), now=datetime(2026, 12, 26, 13, 43, 2))
    assert clip["note"] is None

    saved = store.set_note(clip["id"], "  明显咯咯声  ")
    assert saved is not None and saved["note"] == "明显咯咯声"
    assert store.summary(limit=0)["clips"][0]["note"] == "明显咯咯声"

    cleared = store.set_note(clip["id"], "   ")
    assert cleared["note"] is None
    assert store.set_note(clip["id"], None)["note"] is None
    assert store.set_note("missing_id", "x") is None
    assert store.set_note("../etc/passwd", "x") is None
    with pytest.raises(ValueError):
        store.set_note(clip["id"], "x" * 501)
    with pytest.raises(ValueError):
        store.set_note(clip["id"], 123)

    store.set_note(clip["id"], "扇翅膀后接一声鸟叫")
    reloaded = ClipStore(str(tmp_path))
    assert reloaded.summary(limit=0)["clips"][0]["note"] == "扇翅膀后接一声鸟叫"


def _crisp_event(scores, confidence=0.8):
    return {
        "utterance_start_s": 1.0,
        "utterance_end_s": 1.3,
        "result": {
            "summary": {
                "state": "contact",
                "state_label": "联络叫",
                "state_confidence": confidence,
                "scores": scores,
            },
            "segments": [
                {
                    "features": {
                        "duration_ms": 210,
                        "dominant_hz": 3144,
                        "flatness": 0.12,
                        "harmonicity": 0.71,
                        "fm_span_ratio": 0.27,
                        "bird_band_ratio": 0.85,
                        "vhigh_ratio": 0.02,
                        "rel_db": 0.0,
                    }
                }
            ],
        },
    }


def test_prelabel_auto_labels_confident_crisp_call(tmp_path):
    store = ClipStore(str(tmp_path))
    now = datetime(2026, 12, 26, 15, 0, 1)
    clip = store.save_pcm16(
        pcm_of(1.2),
        SR,
        _crisp_event({"contact": 0.88, "other": 0.05}, confidence=0.8),
        now=now,
    )
    assert clip["manual_label"] == "budgie"
    assert clip["manual_label_source"] == "prelabel"
    assert clip["prelabel_uncertain"] is False
    assert clip["prelabel_confidence"] >= 0.82
    assert "预标注：虎皮鹦鹉" in clip["prelabel_note"]


def test_prelabel_marks_dispersed_probability_as_uncertain(tmp_path):
    summary = {
        "state": "contact",
        "state_confidence": 0.6,
        "scores": {"contact": 0.50, "begging": 0.48, "other": 0.05},
    }
    pre = build_prelabel(summary, _crisp_event({}, 0.6)["result"]["segments"])
    assert pre["prelabel_uncertain"] is True
    assert "判断概率较分散" in pre["prelabel_note"]
    assert "建议人工确认" in pre["prelabel_note"]

    store = ClipStore(str(tmp_path))
    clip = store.save_pcm16(pcm_of(1.2), SR, _crisp_event(summary["scores"], 0.6), now=datetime(2026, 12, 26, 15, 0, 2))
    assert clip["manual_label"] is None
    assert clip["manual_label_source"] is None
    assert clip["prelabel_uncertain"] is True
    assert clip["note"] is None


def test_slice_clip_uses_detected_segments_instead_of_tail_silence():
    seconds = 7.0
    block = SR // 10
    frames = int(seconds * SR)
    arr = np.zeros(frames, dtype="<i2")
    for i in range(frames):
        arr[i] = (i // block) * 100
    buf = arr.tobytes()

    clip = slice_clip_pcm(buf, SR, 6.0, segments=[{"type": "noisy", "start_ms": 200, "end_ms": 500}])
    assert clip is not None
    assert abs(len(clip) / 2 / SR - 1.0) < 0.03
    first_block = int.from_bytes(clip[:2], "little", signed=True) // 100
    last_block = int.from_bytes(clip[-2:], "little", signed=True) // 100
    assert 8 <= first_block <= 11
    assert last_block <= 22

    fallback = slice_clip_pcm(buf, SR, 3.0, segments=[{"type": "other", "start_ms": 100, "end_ms": 400}])
    assert fallback is not None
    assert int.from_bytes(fallback[:2], "little", signed=True) // 100 == 40


def test_prelabel_uncertain_note_asks_for_confirmation():
    summary = {
        "state": "contact",
        "state_confidence": 0.6,
        "scores": {"contact": 0.50, "begging": 0.48, "other": 0.05},
    }
    pre = build_prelabel(summary, _crisp_event({}, 0.6)["result"]["segments"])
    assert pre["prelabel_uncertain"] is True
    assert pre["prelabel_note"].startswith("待确认：疑似虎皮鹦鹉")
    assert "建议人工确认" in pre["prelabel_note"]


def test_clip_store_rejects_empty_or_corrupt_audio_files(tmp_path, monkeypatch):
    import clips as clips_mod

    monkeypatch.setattr(clips_mod, "libsndfile_available", lambda: False)
    store = ClipStore(str(tmp_path))
    clip = store.save_pcm16(pcm_of(1.2), SR, make_event(), now=datetime(2026, 12, 27, 10, 0, 0))
    assert clip is not None
    (tmp_path / clip["file"]).write_bytes(b"")
    reloaded = ClipStore(str(tmp_path))
    assert reloaded.summary(limit=0)["count"] == 0
    assert reloaded.get(clip["id"]) is None

    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir()
    monkeypatch.setattr(clips_mod, "libsndfile_available", lambda: True)

    def empty_write(path, pcm, sr):
        open(path, "wb").close()

    monkeypatch.setattr(clips_mod, "write_flac", empty_write)
    corrupt_store = ClipStore(str(corrupt_dir))
    with pytest.raises(OSError):
        corrupt_store.save_pcm16(pcm_of(1.2), SR, make_event(), now=datetime(2026, 12, 27, 10, 0, 1))
    assert ClipStore(str(corrupt_dir)).summary(limit=0)["count"] == 0


def test_prelabel_rejects_budgie_auto_label_without_full_band_support(tmp_path):
    event = _crisp_event({"contact": 0.88, "other": 0.05}, confidence=0.8)
    event["result"]["segments"][0]["full_band_features"] = {
        "dominant_hz": 450.0,
        "flatness": 0.012,
        "harmonicity": 0.88,
        "fm_span_ratio": 0.2,
        "bird_band_ratio": 0.03,
        "low_band_ratio": 0.95,
        "vhigh_ratio": 0.0,
    }
    store = ClipStore(str(tmp_path))
    clip = store.save_pcm16(pcm_of(1.2), SR, event, now=datetime(2026, 12, 27, 10, 6, 0))
    assert clip is not None
    assert clip["manual_label"] is None
    assert clip["manual_label_source"] is None
    assert clip["prelabel_uncertain"] is True
    assert clip["prelabel_note"].startswith("待确认：疑似虎皮鹦鹉")
    assert "原始全频段支持不足" in clip["prelabel_note"]


def test_prelabel_never_auto_labels_not_bird():
    event = _crisp_event({"other": 0.92, "contact": 0.02}, confidence=0.85)
    event["result"]["summary"]["state"] = "other"
    event["result"]["segments"][0]["features"].update(
        dominant_hz=800,
        flatness=0.35,
        harmonicity=0.9,
        fm_span_ratio=0.5,
        bird_band_ratio=0.05,
        vhigh_ratio=0.0,
    )
    pre = build_prelabel(
        event["result"]["summary"],
        event["result"]["segments"],
        None,
    )
    assert pre["prelabel_label"] == "not_bird"
    assert pre["prelabel_confidence"] >= 0.82
    assert pre["prelabel_uncertain"] is True
    assert pre["prelabel_note"].startswith("待确认：预标注为非鸟叫")


def test_prelabel_does_not_auto_label_borderline_similarity(tmp_path):
    event = _crisp_event({"contact": 0.88, "other": 0.05}, confidence=0.8)
    event["result"]["segments"][0]["features"].update(
        dominant_hz=3800,
        flatness=0.20,
        harmonicity=0.50,
        fm_span_ratio=0.15,
        bird_band_ratio=0.75,
    )
    store = ClipStore(str(tmp_path))
    clip = store.save_pcm16(pcm_of(1.2), SR, event, now=datetime(2026, 12, 27, 10, 5, 0))
    assert clip is not None
    assert clip["manual_label"] is None
    assert clip["manual_label_source"] is None
    assert clip["prelabel_uncertain"] is True
    assert clip["prelabel_note"].startswith("待确认：疑似虎皮鹦鹉")
    assert "相似度一般" in clip["prelabel_note"]
