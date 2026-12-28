import json
import os
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from stats import (  # noqa: E402
    DEFAULT_PRICE_PER_KWH,
    DailyStatsStore,
    PowerMonitor,
    sichuan_price_reference,
)


def make_event(state="chatter", confidence=0.8, types=None, start=0.5, end=1.5, n_segments=3):
    return {
        "utterance_start_s": start,
        "utterance_end_s": end,
        "result": {
            "n_segments": n_segments,
            "summary": {
                "state": state,
                "state_confidence": confidence,
                "type_counts": types or {"short_chirp": 2, "harmonic_phrase": 1},
            },
        },
    }


class FakePlayer:
    def __init__(self, playing=False):
        self.playing = playing

    def status(self):
        return {"playing": self.playing}


def test_daily_summary_aggregates_events(tmp_path):
    store = DailyStatsStore(str(tmp_path))
    now = datetime(2026, 12, 25, 10, 0, 0)
    store.record_event(make_event("chatter", 0.8, start=0.5, end=2.0), now=now)
    store.record_event(make_event("alarm", 0.9, {"alert_call": 1}, start=1.0, end=1.5), now=now)
    store.record_event(make_event("other", 0.7, {}, start=0.0, end=1.0), now=now)
    store.record_event(make_event("contact", 0.6, {"short_chirp": 1}), now=datetime(2026, 12, 25, 11, 30, 0))

    summary = store.daily_summary("2026-12-25")
    assert summary["date"] == "2026-12-25"
    assert summary["calls"] == 3
    assert summary["other_count"] == 1
    assert summary["utterances"] == 4
    assert summary["hourly"][10] == 2
    assert summary["hourly"][11] == 1
    assert summary["state_counts"] == {"chatter": 1, "alarm": 1, "contact": 1}
    breakdown = {row["state"]: row["count"] for row in summary["state_breakdown"]}
    assert breakdown == {"alarm": 1, "begging": 0, "contact": 1, "chatter": 1, "calm": 0}
    types = {row["type"]: row["count"] for row in summary["type_breakdown"]}
    assert types == {"short_chirp": 3, "harmonic_phrase": 1, "alert_call": 1}
    assert summary["total_bird_duration_s"] == 3.0
    assert summary["avg_duration_s"] == 1.0
    assert summary["available_days"] == ["2026-12-25"]
    assert len(summary["recent"]) == 4
    assert summary["recent"][0]["state"] == "contact"
    assert any(r["state"] == "other" and r["bird"] is False for r in summary["recent"])


def test_energy_accumulates_and_persists(tmp_path):
    store = DailyStatsStore(str(tmp_path))
    now = datetime(2026, 12, 25, 12, 0, 0)
    store.add_energy(0.5, 3.0, now=now)
    store.add_energy(0.25, 3.6, now=now)

    raw = json.loads((tmp_path / "2026-12-25.json").read_text(encoding="utf-8"))
    assert raw["energy_wh"] == 0.75

    reloaded = DailyStatsStore(str(tmp_path))
    summary = reloaded.daily_summary("2026-12-25")
    assert summary["power"]["energy_wh"] == 0.75
    assert summary["power"]["kwh"] == 0.0008
    assert summary["power"]["current_w"] == 3.6
    assert summary["power"]["samples"] == 2
    assert summary["power"]["estimated"] is True
    assert "估算" in summary["power"]["note"]


def test_power_monitor_estimates_from_cpu_utilization(tmp_path):
    stat = tmp_path / "stat"
    stat.write_text("cpu 100 0 100 800 0 0 0 0 0 0\ncpu0 0 0 0 0 0 0 0 0 0 0\n", encoding="ascii")
    store = DailyStatsStore(str(tmp_path / "stats"))
    player = FakePlayer(playing=False)
    monitor = PowerMonitor(store, player, stat_path=str(stat))
    t0 = datetime(2026, 12, 25, 12, 0, 0)
    assert monitor.sample(now=t0) is None

    stat.write_text("cpu 160 0 100 840 0 0 0 0 0 0\ncpu0 0 0 0 0 0 0 0 0 0 0\n", encoding="ascii")
    watts = monitor.sample(now=datetime(2026, 12, 25, 12, 0, 10))
    assert abs(watts - 5.0) < 1e-6
    summary = store.daily_summary("2026-12-25")
    assert summary["power"]["samples"] == 1
    assert abs(summary["power"]["energy_wh"] - round(5.0 * 10 / 3600, 3)) < 1e-3

    player.playing = True
    stat.write_text("cpu 160 0 100 890 0 0 0 0 0 0\ncpu0 0 0 0 0 0 0 0 0 0 0\n", encoding="ascii")
    watts = monitor.sample(now=datetime(2026, 12, 25, 12, 0, 20))
    assert abs(watts - (2.9 + 0.6)) < 1e-6


def test_calm_is_not_counted_as_bird_call(tmp_path):
    store = DailyStatsStore(str(tmp_path))
    now = datetime(2026, 12, 25, 10, 0, 0)
    store.record_event(make_event("calm", 0.5), now=now)
    store.record_event(make_event("chatter", 0.8), now=now)
    summary = store.daily_summary("2026-12-25")
    assert summary["calls"] == 1
    assert summary["utterances"] == 1
    assert summary["other_count"] == 0
    assert summary["state_counts"] == {"chatter": 1}
    assert all(ev["state"] != "calm" for ev in summary["recent"])


def test_range_summary_defaults_to_last_seven_days(tmp_path):
    store = DailyStatsStore(str(tmp_path))
    summary = store.range_summary()
    today = datetime.now().date()
    assert summary["range_days"] == 7
    assert summary["end"] == today.isoformat()
    assert summary["start"] == (today - timedelta(days=6)).isoformat()


def test_range_summary_aggregates_days_and_electricity_cost(tmp_path):
    store = DailyStatsStore(str(tmp_path))
    store.add_energy(7.5, 3.0, now=datetime(2026, 12, 24, 12, 0, 0))
    store.add_energy(2.5, 3.1, now=datetime(2026, 12, 25, 12, 0, 0))
    store.record_event(make_event("chatter", 0.8), now=datetime(2026, 12, 24, 10, 0, 0))
    store.record_event(make_event("alarm", 0.9), now=datetime(2026, 12, 25, 11, 0, 0))
    store.record_event(make_event("other", 0.7), now=datetime(2026, 12, 25, 12, 0, 0))

    summary = store.range_summary("2026-12-24", "2026-12-25", price_per_kwh=0.6)
    assert summary["start"] == "2026-12-24"
    assert summary["end"] == "2026-12-25"
    assert summary["range_days"] == 2
    assert summary["calls"] == 2
    assert summary["other_count"] == 1
    assert summary["hourly"][10] == 1 and summary["hourly"][11] == 1
    assert summary["recent"][0]["state"] == "other"
    assert summary["recent"][-1]["state"] == "chatter"
    p = summary["power"]
    assert abs(p["energy_wh"] - 10.0) < 1e-6
    assert abs(p["cost_cny"] - 0.006) < 1e-6
    assert p["price_per_kwh"] == 0.6
    assert p["current_w"] == 3.1

    filtered = store.daily_summary("2026-12-25")
    assert filtered["calls"] == 1
    assert abs(filtered["power"]["cost_cny"] - 0.0015) < 1e-6


def test_range_summary_includes_daily_trend_series(tmp_path):
    store = DailyStatsStore(str(tmp_path))
    store.add_energy(7.5, 3.0, now=datetime(2026, 12, 24, 12, 0, 0))
    store.add_energy(2.5, 3.1, now=datetime(2026, 12, 25, 12, 0, 0))
    store.record_event(make_event("chatter", 0.8, start=0.0, end=2.0), now=datetime(2026, 12, 24, 9, 0, 0))
    store.record_event(make_event("flap", 0.7, {}), now=datetime(2026, 12, 24, 10, 0, 0))
    store.record_event(make_event("other", 0.5, {}), now=datetime(2026, 12, 24, 11, 0, 0))
    ev = make_event("contact", 0.9, start=0.0, end=1.0)
    ev["clip"] = {"id": "other_bird_1", "ts": "2026-12-25T10:00:00", "state": "contact"}
    store.record_event(ev, now=datetime(2026, 12, 25, 10, 0, 0))
    store.update_events_for_clips(
        [{"id": "other_bird_1", "ts": "2026-12-25T10:00:00", "state": "contact"}],
        excluded=True,
        reason="other_bird",
    )
    store.record_event(make_event("alarm", 0.9, start=0.0, end=1.0), now=datetime(2026, 12, 25, 11, 0, 0))

    summary = store.range_summary("2026-12-24", "2026-12-26", price_per_kwh=0.6)
    daily = {row["date"]: row for row in summary["daily"]}
    assert list(daily) == ["2026-12-24", "2026-12-25", "2026-12-26"]
    assert daily["2026-12-24"]["calls"] == 1
    assert daily["2026-12-24"]["flap_count"] == 1
    assert daily["2026-12-24"]["other_count"] == 1
    assert daily["2026-12-24"]["energy_wh"] == 7.5
    assert abs(daily["2026-12-24"]["cost_cny"] - 0.0045) < 1e-6
    assert daily["2026-12-24"]["total_bird_duration_s"] == 2.0
    assert daily["2026-12-24"]["avg_duration_s"] == 2.0
    assert daily["2026-12-24"]["avg_confidence"] == 0.8
    assert daily["2026-12-25"]["calls"] == 1
    assert daily["2026-12-25"]["other_bird_count"] == 1
    assert daily["2026-12-25"]["flap_count"] == 0
    assert daily["2026-12-25"]["other_count"] == 0
    assert daily["2026-12-25"]["energy_wh"] == 2.5
    assert daily["2026-12-26"] == {
        "date": "2026-12-26",
        "calls": 0,
        "other_bird_count": 0,
        "flap_count": 0,
        "other_count": 0,
        "energy_wh": 0.0,
        "cost_cny": 0.0,
        "total_bird_duration_s": 0.0,
        "avg_duration_s": None,
        "avg_confidence": None,
    }


def test_marking_not_bird_or_deleting_clip_excludes_stats_event(tmp_path):
    store = DailyStatsStore(str(tmp_path))
    now = datetime(2026, 12, 25, 10, 0, 0)
    event = make_event("contact", 0.9, {"complex_phrase": 1})
    event["clip"] = {"id": "clip_a", "ts": "2026-12-25T10:00:00", "state": "contact"}
    store.record_event(event, now=now)
    event2 = make_event("other", 0.7, {}, start=0.0, end=1.0)
    event2["clip"] = None
    store.record_event(event2, now=now)
    raw = json.loads((tmp_path / "2026-12-25.json").read_text(encoding="utf-8"))
    assert raw["events"][0]["clip_id"] == "clip_a"
    assert raw["other_count"] == 1
    assert raw["recent_other"][0]["state"] == "other"
    assert raw["recent_other"][0]["clip_id"] is None
    assert store.daily_summary("2026-12-25")["calls"] == 1

    clips = [{"id": "clip_a", "ts": "2026-12-25T10:00:00", "state": "contact"}]
    assert store.update_events_for_clips(clips, excluded=True, reason="non_bird") == 1
    summary = store.daily_summary("2026-12-25")
    assert summary["calls"] == 0
    assert summary["utterances"] == 1
    assert summary["other_count"] == 1
    assert summary["state_counts"] == {}
    assert summary["type_breakdown"] == []
    assert all(ev["state"] != "contact" for ev in summary["recent"])
    raw = json.loads((tmp_path / "2026-12-25.json").read_text(encoding="utf-8"))
    assert raw["events"][0]["excluded"] is True
    assert raw["events"][0]["excluded_reason"] == "non_bird"

    assert store.update_events_for_clips(clips, excluded=False) == 1
    summary = store.daily_summary("2026-12-25")
    assert summary["calls"] == 1
    assert summary["state_counts"] == {"contact": 1}

    assert store.update_events_for_clips(clips, excluded=True, reason="deleted") == 1
    assert store.daily_summary("2026-12-25")["calls"] == 0
    assert store.update_events_for_clips(clips, excluded=True, reason="deleted") == 0


def test_legacy_stats_event_without_clip_id_matches_by_ts_and_state(tmp_path):
    store = DailyStatsStore(str(tmp_path))
    now = datetime(2026, 12, 25, 10, 0, 0)
    store.record_event(make_event("begging", 0.85, {"noisy": 1}), now=now)
    clips = [{"id": "legacy_1", "ts": "2026-12-25T10:00:00", "state": "begging"}]
    assert store.update_events_for_clips(clips, excluded=True, reason="deleted") == 1
    summary = store.daily_summary("2026-12-25")
    assert summary["calls"] == 0
    raw = json.loads((tmp_path / "2026-12-25.json").read_text(encoding="utf-8"))
    assert raw["events"][0]["clip_id"] == "legacy_1"
    assert raw["events"][0]["excluded"] is True


def test_other_bird_label_is_counted_separately_from_budgie_calls(tmp_path):
    store = DailyStatsStore(str(tmp_path))
    now = datetime(2026, 12, 25, 10, 0, 0)
    for cid, state in (("clip_a", "contact"), ("clip_b", "begging"), ("clip_c", "contact")):
        ev = make_event(state, 0.8)
        ev["clip"] = {"id": cid, "ts": "2026-12-25T10:00:00", "state": state}
        store.record_event(ev, now=now)

    clips = [{"id": "clip_a", "ts": "2026-12-25T10:00:00", "state": "contact"}]
    assert store.update_events_for_clips(clips, excluded=True, reason="other_bird") == 1
    summary = store.daily_summary("2026-12-25")
    assert summary["calls"] == 2
    assert summary["other_bird_count"] == 1
    assert summary["other_count"] == 0
    assert summary["utterances"] == 2
    assert summary["state_counts"] == {"begging": 1, "contact": 1}

    assert store.update_events_for_clips(clips, excluded=False) == 1
    summary = store.daily_summary("2026-12-25")
    assert summary["calls"] == 3
    assert summary["other_bird_count"] == 0


def test_sichuan_price_reference_uses_current_month_tiers():
    assert DEFAULT_PRICE_PER_KWH == 0.6
    winter = sichuan_price_reference(datetime(2026, 12, 28))
    assert "2026年12月" in winter
    assert "非夏季" in winter
    assert "0–180" in winter and "181–280" in winter and "280 度以上" in winter
    assert "0.5224" in winter and "0.6224" in winter and "0.8224" in winter
    summer = sichuan_price_reference(datetime(2027, 7, 1))
    assert "2027年7月" in summer
    assert "夏季" in summer
    assert "0–260" in summer and "460 度以上" in summer


def test_flap_is_tracked_separately_from_bird_calls(tmp_path):
    store = DailyStatsStore(str(tmp_path))
    now = datetime(2026, 12, 25, 10, 0, 0)
    event = make_event("flap", 0.7, {})
    event["clip"] = {"id": "clip_flap", "ts": "2026-12-25T10:00:00", "state": "flap"}
    store.record_event(event, now=now)
    summary = store.daily_summary("2026-12-25")
    assert summary["calls"] == 0
    assert summary["flap_count"] == 1
    assert summary["other_count"] == 0
    assert summary["recent"][0]["state"] == "flap"
    assert summary["recent"][0]["bird"] is False

    clips = [{"id": "clip_flap", "ts": "2026-12-25T10:00:00", "state": "flap"}]
    assert store.update_events_for_clips(clips, excluded=True, reason="non_bird") == 1
    summary = store.daily_summary("2026-12-25")
    assert summary["flap_count"] == 0
    assert summary["other_count"] == 0
