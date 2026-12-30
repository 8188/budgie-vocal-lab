import json
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from system_monitor import (  # noqa: E402
    ServerHealthTracker,
    SystemMonitor,
    parse_cpu_times,
    parse_meminfo,
    parse_throttled,
)


class FakeStatVfs:
    f_blocks = 1000
    f_bfree = 400
    f_bavail = 350
    f_frsize = 4096
    f_bsize = 4096


def test_parse_cpu_and_meminfo():
    idle, total = parse_cpu_times("cpu 100 5 50 800 50 0 0 0 0 0\ncpu0 10 0 5 80\n")
    assert idle == 850
    assert total == 1005

    mem = parse_meminfo(
        "MemTotal:        1000 kB\nMemFree:          200 kB\nMemAvailable:     400 kB\n"
    )
    assert mem == {
        "total_bytes": 1000 * 1024,
        "available_bytes": 400 * 1024,
        "used_bytes": 600 * 1024,
        "percent": 60.0,
    }
    fallback = parse_meminfo("MemTotal: 1000 kB\nMemFree: 200 kB\nBuffers: 100 kB\nCached: 100 kB\n")
    assert fallback["available_bytes"] == 400 * 1024


def test_parse_throttled_flags():
    parsed = parse_throttled("throttled=0x50005\n")
    assert parsed["available"] is True
    assert parsed["raw"] == "0x50005"
    assert parsed["value"] == 0x50005
    assert parsed["under_voltage_now"] is True
    assert parsed["throttled_now"] is True
    assert parsed["freq_capped_now"] is False
    assert parsed["soft_temp_limit_now"] is False
    assert parsed["under_voltage_occurred"] is True
    assert parsed["throttled_occurred"] is True
    assert parsed["freq_capped_occurred"] is False
    assert parsed["active"] is True
    assert parsed["occurred"] is True

    healthy = parse_throttled("throttled=0x0")
    assert healthy["available"] is True
    assert healthy["active"] is False
    assert healthy["occurred"] is False

    invalid = parse_throttled("not a value")
    assert invalid["available"] is False
    assert invalid["active"] is False


def test_server_health_tracker_counts_restarts(tmp_path):
    path = tmp_path / "server_health.json"
    times = [datetime(2026, 12, 27, 10, 0, 0), datetime(2026, 12, 27, 11, 0, 0)]

    first = ServerHealthTracker(str(path), now_fn=lambda: times[0])
    assert first.status() == {
        "disconnect_count": 0,
        "started_at": "2026-12-27T10:00:00",
        "last_disconnect_at": None,
    }
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["disconnect_count"] == 0
    assert raw["last_started_at"] == "2026-12-27T10:00:00"

    second = ServerHealthTracker(str(path), now_fn=lambda: times[1])
    assert second.status() == {
        "disconnect_count": 1,
        "started_at": "2026-12-27T11:00:00",
        "last_disconnect_at": "2026-12-27T11:00:00",
    }

    third = ServerHealthTracker(str(path), now_fn=lambda: times[1])
    assert third.status()["disconnect_count"] == 2
    assert server_health_status_after_reload(path)["disconnect_count"] == 2


def server_health_status_after_reload(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_system_monitor_snapshot_uses_delta_cache_and_low_cost_sources(tmp_path):
    stat_file = tmp_path / "stat"
    meminfo_file = tmp_path / "meminfo"
    uptime_file = tmp_path / "uptime"
    thermal_file = tmp_path / "temp"
    stat_file.write_text("cpu 100 0 100 800 0 0 0 0 0 0\n", encoding="ascii")
    meminfo_file.write_text(
        "MemTotal: 2048 kB\nMemAvailable: 1024 kB\n", encoding="ascii"
    )
    uptime_file.write_text("12345.67 100.0\n", encoding="ascii")
    thermal_file.write_text("45000\n", encoding="ascii")
    clock = [10.0]
    wall = [1700000000.0]

    monitor = SystemMonitor(
        root="/",
        stat_path=str(stat_file),
        meminfo_path=str(meminfo_file),
        uptime_path=str(uptime_file),
        thermal_path=str(thermal_file),
        statvfs_fn=lambda _path: FakeStatVfs(),
        loadavg_fn=lambda: (0.12, 0.34, 0.56),
        vcgencmd_fn=lambda: "throttled=0x50005\n",
        now_fn=lambda: clock[0],
        wall_fn=lambda: wall[0],
        cache_ttl=2.0,
    )
    monitor.prime()
    first = monitor.snapshot()
    assert first["cpu"]["percent"] is None
    assert first["service_uptime_s"] == 0.0

    stat_file.write_text("cpu 160 0 100 840 0 0 0 0 0 0\n", encoding="ascii")
    clock[0] = 12.5
    wall[0] = 1700000010.0
    snap = monitor.snapshot()
    assert snap["cpu"]["percent"] == 60.0
    assert snap["cpu"]["cores"] == os.cpu_count()
    assert snap["cpu"]["load"] == [0.12, 0.34, 0.56]
    assert snap["cpu"]["temp_c"] == 45.0
    assert snap["memory"]["percent"] == 50.0
    assert snap["disk"]["total_bytes"] == 1000 * 4096
    assert snap["disk"]["free_bytes"] == 350 * 4096
    assert snap["disk"]["used_bytes"] == 600 * 4096
    assert snap["uptime_s"] == 12345.7
    assert snap["service_uptime_s"] == 2.5
    assert snap["updated"] == 1700000010.0
    assert snap["throttled"]["available"] is True
    assert snap["throttled"]["raw"] == "0x50005"
    assert snap["throttled"]["under_voltage_now"] is True
    assert snap["throttled"]["active"] is True

    # 2 秒缓存内重复请求不再读文件，也不破坏下一段 CPU 增量
    stat_file.write_text("cpu 9999 0 9999 9999 0 0 0 0 0 0\n", encoding="ascii")
    meminfo_file.write_text("MemTotal: 2048 kB\nMemAvailable: 0 kB\n", encoding="ascii")
    clock[0] = 13.0
    cached = monitor.snapshot()
    assert cached == snap


def test_system_monitor_handles_missing_vcgencmd(tmp_path):
    stat_file = tmp_path / "stat"
    meminfo_file = tmp_path / "meminfo"
    uptime_file = tmp_path / "uptime"
    thermal_file = tmp_path / "temp"
    stat_file.write_text("cpu 100 0 100 800 0 0 0 0 0 0\n", encoding="ascii")
    meminfo_file.write_text("MemTotal: 2048 kB\nMemAvailable: 1024 kB\n", encoding="ascii")
    uptime_file.write_text("10.0 0.0\n", encoding="ascii")
    thermal_file.write_text("40000\n", encoding="ascii")

    def missing():
        raise FileNotFoundError("vcgencmd")

    monitor = SystemMonitor(
        stat_path=str(stat_file),
        meminfo_path=str(meminfo_file),
        uptime_path=str(uptime_file),
        thermal_path=str(thermal_file),
        statvfs_fn=lambda _path: FakeStatVfs(),
        loadavg_fn=lambda: (0.0, 0.0, 0.0),
        vcgencmd_fn=missing,
        now_fn=lambda: 10.0,
        wall_fn=lambda: 1700000000.0,
    )
    snap = monitor.snapshot()
    assert snap["throttled"]["available"] is False
    assert snap["throttled"]["active"] is False
    assert snap["cpu"]["cores"] == os.cpu_count()
