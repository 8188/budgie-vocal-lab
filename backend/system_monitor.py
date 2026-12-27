from __future__ import annotations

import copy
import json
import os
import threading
import time
from datetime import datetime


def parse_cpu_times(text: str) -> tuple[int, int]:
    for line in text.splitlines():
        if line.startswith("cpu "):
            parts = line.split()
            values = [int(v) for v in parts[1:]]
            if len(values) < 4:
                break
            idle = values[3] + (values[4] if len(values) > 4 else 0)
            return idle, sum(values)
    raise ValueError("无法解析 /proc/stat")


def parse_meminfo(text: str) -> dict:
    values = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.split()
        if not parts:
            continue
        try:
            values[key] = int(parts[0]) * 1024
        except ValueError:
            continue
    total = int(values.get("MemTotal", 0))
    if "MemAvailable" in values:
        available = int(values["MemAvailable"])
    else:
        available = (
            int(values.get("MemFree", 0))
            + int(values.get("Buffers", 0))
            + int(values.get("Cached", 0))
        )
    available = max(0, min(total, available))
    used = max(0, total - available)
    percent = round(used / total * 100.0, 1) if total else 0.0
    return {
        "total_bytes": total,
        "available_bytes": available,
        "used_bytes": used,
        "percent": percent,
    }


class ServerHealthTracker:
    """持久化服务启动次数：在线时间清零（服务重启或树莓派重启）时累计断线次数。"""

    def __init__(self, state_path: str, now_fn=datetime.now):
        self.state_path = state_path
        self._lock = threading.Lock()
        self._now = now_fn
        started_at = self._now().isoformat(timespec="seconds")
        prev = self._load()
        self._disconnect_count = max(0, int(prev.get("disconnect_count", 0) or 0))
        self._last_disconnect_at = prev.get("last_disconnect_at")
        if prev.get("last_started_at"):
            self._disconnect_count += 1
            self._last_disconnect_at = started_at
        self._started_at = started_at
        self._save()

    def _load(self) -> dict:
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save(self) -> None:
        directory = os.path.dirname(self.state_path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        tmp = self.state_path + ".tmp"
        state = {
            "disconnect_count": self._disconnect_count,
            "last_disconnect_at": self._last_disconnect_at,
            "last_started_at": self._started_at,
        }
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, self.state_path)

    def status(self) -> dict:
        with self._lock:
            return {
                "disconnect_count": self._disconnect_count,
                "started_at": self._started_at,
                "last_disconnect_at": self._last_disconnect_at,
            }


class SystemMonitor:
    """通过 procfs/statvfs 增量读取系统状态，不启动外部命令，结果短暂缓存。"""

    def __init__(
        self,
        root: str = "/",
        stat_path: str = "/proc/stat",
        meminfo_path: str = "/proc/meminfo",
        uptime_path: str = "/proc/uptime",
        thermal_path: str = "/sys/class/thermal/thermal_zone0/temp",
        statvfs_fn=None,
        loadavg_fn=None,
        now_fn=time.monotonic,
        wall_fn=time.time,
        cache_ttl: float = 2.0,
    ):
        self.root = root
        self.stat_path = stat_path
        self.meminfo_path = meminfo_path
        self.uptime_path = uptime_path
        self.thermal_path = thermal_path
        self._statvfs = statvfs_fn or getattr(os, "statvfs", None)
        self._loadavg = loadavg_fn or getattr(os, "getloadavg", None)
        self._now = now_fn
        self._wall = wall_fn
        self._started_mono = self._now()
        self._cache_ttl = max(0.0, float(cache_ttl))
        self._lock = threading.Lock()
        self._last_cpu = None
        self._cached = None
        self._cached_ts = 0.0

    def _read_cpu(self) -> tuple[int, int]:
        with open(self.stat_path, "r", encoding="ascii") as f:
            return parse_cpu_times(f.read())

    def prime(self) -> None:
        with self._lock:
            try:
                self._last_cpu = self._read_cpu()
            except Exception:
                self._last_cpu = None
            self._cached = None
            self._cached_ts = 0.0

    def _read_thermal(self):
        try:
            with open(self.thermal_path, "r", encoding="ascii") as f:
                raw = f.read().strip()
            value = float(raw)
            return round(value / 1000.0 if abs(value) > 500 else value, 1)
        except Exception:
            return None

    def _read_uptime(self):
        try:
            with open(self.uptime_path, "r", encoding="ascii") as f:
                return round(float(f.read().split()[0]), 1)
        except Exception:
            return None

    def _read_memory(self) -> dict:
        try:
            with open(self.meminfo_path, "r", encoding="ascii") as f:
                return parse_meminfo(f.read())
        except Exception:
            return {"total_bytes": 0, "available_bytes": 0, "used_bytes": 0, "percent": 0.0}

    def _read_disk(self) -> dict:
        try:
            if self._statvfs is None:
                raise RuntimeError("statvfs 不可用")
            st = self._statvfs(self.root)
            frsize = int(getattr(st, "f_frsize", 0) or getattr(st, "f_bsize", 0))
            total = int(st.f_blocks) * frsize
            free = int(st.f_bavail) * frsize
            used = max(0, (int(st.f_blocks) - int(st.f_bfree)) * frsize)
            percent = round(used / total * 100.0, 1) if total else 0.0
            return {
                "total_bytes": total,
                "used_bytes": used,
                "free_bytes": free,
                "percent": percent,
            }
        except Exception:
            return {"total_bytes": 0, "used_bytes": 0, "free_bytes": 0, "percent": 0.0}

    def _read_load(self) -> list[float]:
        try:
            if self._loadavg is None:
                return []
            load = self._loadavg()
            return [round(float(v), 2) for v in load[:3]]
        except Exception:
            return []

    def snapshot(self) -> dict:
        now = self._now()
        with self._lock:
            if self._cached is not None and now - self._cached_ts < self._cache_ttl:
                return copy.deepcopy(self._cached)
            cpu_percent = None
            try:
                idle, total = self._read_cpu()
                prev = self._last_cpu
                self._last_cpu = (idle, total)
                if prev is not None:
                    d_total = total - prev[1]
                    d_idle = idle - prev[0]
                    if d_total > 0:
                        cpu_percent = round(max(0.0, min(1.0, 1.0 - d_idle / d_total)) * 100.0, 1)
            except Exception:
                self._last_cpu = None
            payload = {
                "cpu": {
                    "percent": cpu_percent,
                    "cores": os.cpu_count(),
                    "load": self._read_load(),
                    "temp_c": self._read_thermal(),
                },
                "memory": self._read_memory(),
                "disk": self._read_disk(),
                "uptime_s": self._read_uptime(),
                "service_uptime_s": round(max(0.0, now - self._started_mono), 1),
                "updated": round(self._wall(), 3),
            }
            self._cached = payload
            self._cached_ts = now
            return copy.deepcopy(payload)
