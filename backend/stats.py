from __future__ import annotations

import json
import os
import re
import threading
from collections import Counter
from datetime import datetime, timedelta

from analysis.classify import BIRD_CALL_STATE_SET, ELEMENT_TYPES, STATE_LABELS

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STATE_ORDER = ("alarm", "begging", "contact", "chatter", "calm")
DEFAULT_PRICE_PER_KWH = 0.6
POWER_NOTE = "树莓派 4B 没有硬件电量计，这里按 CPU 占用和扬声器播放状态估算，仅供参考。"
COST_NOTE = "电费按填写的电价（元/千瓦时）估算，不包含峰谷电价差异。"
SICHUAN_TIER_PRICES = (0.5224, 0.6224, 0.8224)


def sichuan_price_reference(now: datetime | None = None) -> str:
    """四川省居民阶梯电价参考，按当月是否为夏季（7–9月）给出档位。"""
    now = now or datetime.now()
    month = now.month
    if month in (7, 8, 9):
        season = "夏季（7–9月）"
        tiers = "第一档 0–260 度 0.5224 元/kWh，第二档 261–460 度 0.6224 元/kWh，第三档 460 度以上 0.8224 元/kWh"
    else:
        season = "非夏季（1–6月、10–12月）"
        tiers = "第一档 0–180 度 0.5224 元/kWh，第二档 181–280 度 0.6224 元/kWh，第三档 280 度以上 0.8224 元/kWh"
    return (
        f"四川省居民阶梯电价参考（{now.year}年{month}月，{season}，每月电量）：{tiers}；"
        f"页面默认电价 {DEFAULT_PRICE_PER_KWH:.2f} 元/kWh，电费按填写电价估算，未自动套用阶梯。"
    )


def _empty_day(day: str) -> dict:
    return {
        "date": day,
        "events": [],
        "other_count": 0,
        "recent_other": [],
        "energy_wh": 0.0,
        "power": {
            "energy_wh": 0.0,
            "current_w": 0.0,
            "estimated": True,
            "samples": 0,
            "updated": None,
        },
        "updated": None,
    }


def _parse_day(day: str) -> datetime:
    if not DATE_RE.match(day or ""):
        raise ValueError("日期格式应为 YYYY-MM-DD")
    return datetime.strptime(day, "%Y-%m-%d")


class DailyStatsStore:
    """按自然日把叫声事件和估算耗电写入 data/stats/YYYY-MM-DD.json。"""

    def __init__(self, directory: str):
        self.directory = directory
        os.makedirs(directory, exist_ok=True)
        self._lock = threading.Lock()

    def _path(self, day: str) -> str:
        return os.path.join(self.directory, f"{day}.json")

    def _load(self, day: str) -> dict:
        path = self._path(day)
        if not os.path.exists(path):
            return _empty_day(day)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return _empty_day(day)
        data.setdefault("events", [])
        if "other_count" not in data or "recent_other" not in data:
            # 兼容旧格式：把大量“其他声音”折叠为计数+最近 20 条，避免每次重写整份大文件
            others = [ev for ev in data["events"] if isinstance(ev, dict) and ev.get("state") == "other"]
            data["events"] = [
                ev for ev in data["events"] if not (isinstance(ev, dict) and ev.get("state") == "other")
            ]
            data["other_count"] = int(data.get("other_count", 0) or 0) + len(others)
            recent_other = list(data.get("recent_other") or [])
            if others:
                recent_other = (recent_other + others)[-20:]
            data["recent_other"] = recent_other[-20:]
        data.setdefault("other_count", 0)
        data.setdefault("recent_other", [])
        data.setdefault("energy_wh", 0.0)
        data.setdefault("power", _empty_day(day)["power"])
        data.setdefault("updated", None)
        return data

    def _save(self, day: str, data: dict) -> None:
        path = self._path(day)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)

    def record_event(self, event: dict, now: datetime | None = None) -> None:
        now = now or datetime.now()
        day = now.date().isoformat()
        result = event.get("result", {})
        summary = result.get("summary", {})
        state = summary.get("state", "other")
        if state == "calm":
            return
        clip = event.get("clip")
        clip_id = clip.get("id") if isinstance(clip, dict) else None
        rec = {
            "ts": now.isoformat(timespec="seconds"),
            "hour": now.hour,
            "state": state,
            "confidence": summary.get("state_confidence"),
            "duration_s": round(
                max(0.0, float(event.get("utterance_end_s", 0.0)) - float(event.get("utterance_start_s", 0.0))), 2
            ),
            "n_segments": int(result.get("n_segments", 0)),
            "types": dict(summary.get("type_counts", {})),
            "bird": state in BIRD_CALL_STATE_SET,
            "clip_id": clip_id,
        }
        with self._lock:
            data = self._load(day)
            if state == "other":
                data["other_count"] = int(data.get("other_count", 0)) + 1
                data["recent_other"] = (list(data.get("recent_other") or []) + [rec])[-20:]
            else:
                data["events"].append(rec)
            data["updated"] = now.isoformat(timespec="seconds")
            self._save(day, data)

    def update_events_for_clips(
        self, clips: list[dict], excluded: bool, reason: str | None = None
    ) -> int:
        """按 clip_id 设置统计事件的剔除状态；旧事件没有 clip_id 时按 ts+state 回退匹配。"""
        by_id: dict[str, dict] = {}
        legacy_map: dict[tuple[str, str], str] = {}
        for clip in clips:
            cid = clip.get("id")
            if not isinstance(cid, str) or not cid:
                continue
            by_id[cid] = clip
            ts = clip.get("ts")
            state = clip.get("state")
            if isinstance(ts, str) and isinstance(state, str):
                legacy_map[(ts, state)] = cid
        if not by_id:
            return 0
        updated = 0
        with self._lock:
            names = sorted(
                f for f in os.listdir(self.directory) if f.endswith(".json") and DATE_RE.match(f[:-5])
            )
            for name in names:
                day = name[:-5]
                data = self._load(day)
                changed = False
                for ev in data.get("events", []):
                    matched = ev.get("clip_id") if ev.get("clip_id") in by_id else None
                    if matched is None and not ev.get("clip_id") and ev.get("bird"):
                        matched = legacy_map.get((ev.get("ts"), ev.get("state")))
                    if matched is None:
                        continue
                    if not ev.get("clip_id"):
                        ev["clip_id"] = matched
                        changed = True
                    if excluded:
                        if ev.get("excluded") is not True or ev.get("excluded_reason") != reason:
                            ev["excluded"] = True
                            ev["excluded_reason"] = reason or "manual"
                            changed = True
                            updated += 1
                    else:
                        if ev.get("excluded") or "excluded_reason" in ev:
                            ev.pop("excluded", None)
                            ev.pop("excluded_reason", None)
                            changed = True
                            updated += 1
                if changed:
                    self._save(day, data)
        return updated

    def add_energy(self, energy_wh_delta: float, watts: float, now: datetime | None = None) -> None:
        now = now or datetime.now()
        day = now.date().isoformat()
        with self._lock:
            data = self._load(day)
            total = float(data.get("energy_wh", 0.0)) + max(0.0, energy_wh_delta)
            power = data.setdefault("power", {})
            power.update(
                {
                    "energy_wh": round(total, 4),
                    "kwh": round(total / 1000.0, 4),
                    "current_w": round(float(watts), 2),
                    "estimated": True,
                    "samples": int(power.get("samples", 0)) + 1,
                    "updated": now.isoformat(timespec="seconds"),
                }
            )
            data["energy_wh"] = round(total, 4)
            data["updated"] = now.isoformat(timespec="seconds")
            self._save(day, data)

    def range_summary(
        self,
        start_day: str | None = None,
        end_day: str | None = None,
        price_per_kwh: float = DEFAULT_PRICE_PER_KWH,
        max_days: int = 366,
    ) -> dict:
        today_date = datetime.now().date()
        today = today_date.isoformat()
        if not start_day and not end_day:
            start_day = (today_date - timedelta(days=6)).isoformat()
            end_day = today
        start_day = start_day or end_day or today
        end_day = end_day or start_day
        start_d = _parse_day(start_day)
        end_d = _parse_day(end_day)
        if end_d < start_d:
            raise ValueError("开始日期不能晚于结束日期")
        span = (end_d - start_d).days + 1
        if span > max_days:
            raise ValueError(f"时间范围不能超过 {max_days} 天")
        try:
            price = max(0.0, float(price_per_kwh))
        except (TypeError, ValueError):
            price = DEFAULT_PRICE_PER_KWH

        days = [(start_d + timedelta(days=i)).date().isoformat() for i in range(span)]
        events: list[dict] = []
        energy_wh = 0.0
        samples = 0
        current_w = 0.0
        latest_power_ts = ""
        latest_updated = None
        with self._lock:
            loaded = [self._load(day) for day in days]
            available = sorted(
                (
                    f[:-5]
                    for f in os.listdir(self.directory)
                    if f.endswith(".json") and DATE_RE.match(f[:-5])
                ),
                reverse=True,
            )[:14]
        other_bird_events: list[dict] = []
        other_count = 0
        other_recent: list[dict] = []
        daily: list[dict] = []
        for day, data in zip(days, loaded):
            if data.get("updated"):
                latest_updated = max(latest_updated or "", data["updated"])
            day_events = data.get("events", [])
            day_allowed: list[dict] = []
            day_other_bird: list[dict] = []
            for ev in day_events:
                if ev.get("state") == "calm":
                    continue
                if ev.get("excluded"):
                    if ev.get("excluded_reason") == "other_bird":
                        day_other_bird.append(ev)
                        other_bird_events.append(ev)
                    continue
                day_allowed.append(ev)
                events.append(ev)
            day_other_raw = int(data.get("other_count", 0) or 0)
            other_count += day_other_raw
            other_recent.extend(data.get("recent_other") or [])
            power = data.get("power") or {}
            day_energy_wh = float(power.get("energy_wh", data.get("energy_wh", 0.0)) or 0.0)
            energy_wh += day_energy_wh
            samples += int(power.get("samples", 0) or 0)
            updated_ts = str(power.get("updated") or "")
            if updated_ts >= latest_power_ts and int(power.get("samples", 0) or 0) > 0:
                latest_power_ts = updated_ts
                current_w = float(power.get("current_w", 0.0) or 0.0)
            day_bird = [e for e in day_allowed if e.get("state") in BIRD_CALL_STATE_SET]
            day_flap = [e for e in day_allowed if e.get("state") == "flap"]
            day_confs = [
                e["confidence"] for e in day_bird if isinstance(e.get("confidence"), (int, float))
            ]
            day_durations = [
                e.get("duration_s", 0.0)
                for e in day_bird
                if isinstance(e.get("duration_s"), (int, float))
            ]
            daily.append(
                {
                    "date": day,
                    "calls": len(day_bird),
                    "other_bird_count": len(day_other_bird),
                    "flap_count": len(day_flap),
                    "other_count": day_other_raw,
                    "energy_wh": round(day_energy_wh, 3),
                    "cost_cny": round(day_energy_wh / 1000.0 * price, 6),
                    "total_bird_duration_s": round(sum(day_durations), 1),
                    "avg_duration_s": (
                        round(sum(day_durations) / len(day_durations), 2) if day_durations else None
                    ),
                    "avg_confidence": (
                        round(sum(day_confs) / len(day_confs), 2) if day_confs else None
                    ),
                }
            )

        bird_events = [e for e in events if e.get("state") in BIRD_CALL_STATE_SET]
        flap_events = [e for e in events if e.get("state") == "flap"]
        state_counts = Counter(e.get("state") for e in bird_events)

        hourly = [0] * 24
        type_counts: Counter = Counter()
        for e in bird_events:
            hourly[int(e.get("hour", 0)) % 24] += 1
            for t, c in (e.get("types") or {}).items():
                type_counts[t] += int(c)

        confs = [e["confidence"] for e in bird_events if isinstance(e.get("confidence"), (int, float))]
        durations = [e.get("duration_s", 0.0) for e in bird_events if isinstance(e.get("duration_s"), (int, float))]

        recent = []
        recent_pool = sorted(
            events + other_recent, key=lambda e: str(e.get("ts") or "")
        )
        for e in reversed(recent_pool[-20:]):
            recent.append(
                {
                    "ts": e.get("ts"),
                    "state": e.get("state"),
                    "state_label": STATE_LABELS.get(e.get("state"), e.get("state")),
                    "confidence": e.get("confidence"),
                    "duration_s": e.get("duration_s"),
                    "bird": e.get("state") in BIRD_CALL_STATE_SET,
                }
            )

        kwh = energy_wh / 1000.0
        cost_cny = kwh * price
        return {
            "date": end_day,
            "start": start_day,
            "end": end_day,
            "today": today,
            "range_days": span,
            "calls": len(bird_events),
            "flap_count": len(flap_events),
            "other_bird_count": len(other_bird_events),
            "other_count": other_count,
            "utterances": len(events) + other_count,
            "state_counts": dict(state_counts),
            "state_breakdown": [
                {"state": s, "label": STATE_LABELS.get(s, s), "count": int(state_counts.get(s, 0))}
                for s in STATE_ORDER
            ],
            "type_breakdown": [
                {"type": t, "label": ELEMENT_TYPES.get(t, {}).get("label", t), "count": int(c)}
                for t, c in type_counts.most_common()
            ],
            "hourly": hourly,
            "daily": daily,
            "avg_confidence": round(sum(confs) / len(confs), 2) if confs else None,
            "avg_duration_s": round(sum(durations) / len(durations), 2) if durations else None,
            "total_bird_duration_s": round(sum(durations), 1),
            "recent": recent,
            "power": {
                "energy_wh": round(energy_wh, 3),
                "kwh": round(kwh, 4),
                "current_w": round(current_w, 2),
                "samples": samples,
                "estimated": True,
                "price_per_kwh": round(price, 4),
                "cost_cny": round(cost_cny, 6),
                "note": POWER_NOTE,
                "cost_note": COST_NOTE,
                "price_reference": sichuan_price_reference(),
            },
            "available_days": available,
            "updated": latest_updated,
        }

    def daily_summary(
        self, day: str | None = None, price_per_kwh: float = DEFAULT_PRICE_PER_KWH
    ) -> dict:
        day = day or datetime.now().date().isoformat()
        return self.range_summary(day, day, price_per_kwh=price_per_kwh, max_days=1)


class PowerMonitor:
    """用 /proc/stat 的 CPU 占用 + 播放状态粗略估算整机功率（瓦）并按天累计 Wh。"""

    IDLE_W = 2.9
    LOAD_DELTA_W = 3.5
    AUDIO_W = 0.6

    def __init__(self, store: DailyStatsStore, player, stat_path: str = "/proc/stat"):
        self.store = store
        self.player = player
        self.stat_path = stat_path
        self._last = None

    def _read_cpu(self) -> tuple[int, int]:
        with open(self.stat_path, "r", encoding="ascii") as f:
            parts = f.readline().split()
        values = [int(v) for v in parts[1:]]
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return idle, sum(values)

    def sample(self, now: datetime | None = None) -> float | None:
        try:
            idle, total = self._read_cpu()
        except Exception:
            return None
        now = now or datetime.now()
        prev = self._last
        self._last = (idle, total, now)
        if prev is None:
            return None
        dt = (now - prev[2]).total_seconds()
        if dt <= 0 or dt > 300:
            return None
        d_total = total - prev[1]
        d_idle = idle - prev[0]
        if d_total <= 0:
            return None
        util = max(0.0, min(1.0, 1.0 - d_idle / d_total))
        try:
            playing = bool(self.player.status().get("playing"))
        except Exception:
            playing = False
        watts = self.IDLE_W + self.LOAD_DELTA_W * util + (self.AUDIO_W if playing else 0.0)
        self.store.add_energy(watts * dt / 3600.0, watts, now)
        return watts
