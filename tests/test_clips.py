import json
import os
import sys
import wave
from datetime import datetime

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from clips import ClipStore, slice_clip_pcm  # noqa: E402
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


def test_clip_store_saves_bird_clips_and_reports_bytes(tmp_path):
    store = ClipStore(str(tmp_path))
    now = datetime(2026, 12, 25, 14, 3, 5)
    clip = store.save_pcm16(pcm_of(1.5), SR, make_event(), now=now)
    assert clip is not None
    assert clip["state"] == "chatter"
    assert clip["duration_s"] == 1.5
    assert clip["ts"] == "2026-12-25T14:03:05"
    path = tmp_path / clip["file"]
    assert path.exists()
    with wave.open(str(path), "rb") as w:
        assert w.getnchannels() == 1
        assert w.getsampwidth() == 2
        assert w.getframerate() == SR
        assert abs(w.getnframes() / SR - 1.5) < 0.01

    assert store.save_pcm16(pcm_of(1.5), SR, make_event("other"), now=now) is None
    assert store.save_pcm16(pcm_of(1.5), SR, make_event("calm"), now=now) is None

    flap_clip = store.save_pcm16(pcm_of(1.5), SR, make_event("flap"), now=now)
    assert flap_clip is not None and flap_clip["state"] == "flap"

    summary = store.summary()
    assert summary["count"] == 2
    assert len(summary["clips"]) == 2
    assert summary["total_bytes"] == path.stat().st_size + (tmp_path / flap_clip["file"]).stat().st_size

    found = store.get(clip["id"])
    assert found is not None and found[0]["id"] == clip["id"]
    assert store.get("../etc/passwd") is None

    reloaded = ClipStore(str(tmp_path))
    assert reloaded.summary()["count"] == 2
    index = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    assert index["clips"][0]["id"] == clip["id"]


def test_clip_store_does_not_auto_delete(tmp_path):
    store = ClipStore(str(tmp_path))
    ids = []
    for i in range(6):
        clip = store.save_pcm16(
            pcm_of(1.0, 1200 + i), SR, make_event(), now=datetime(2026, 12, 25, 14, 0, i)
        )
        ids.append(clip["id"])
    summary = store.summary()
    assert summary["count"] == 6
    assert [c["id"] for c in summary["clips"]] == list(reversed(ids))
    assert all((tmp_path / f"{cid}.wav").exists() for cid in ids)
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
