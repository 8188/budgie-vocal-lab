import os
import sys
import threading
import time
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

import audio_io  # noqa: E402
from audio_io import MicHub  # noqa: E402
from quiet_hours import CN_TZ, in_quiet_hours, quiet_info, quiet_period_key  # noqa: E402


def at(month, day, hour, minute=0):
    return datetime(2026, month, day, hour, minute, tzinfo=CN_TZ)


def test_quiet_hours_boundaries():
    assert in_quiet_hours(at(12, 28, 19, 59)) is False
    assert in_quiet_hours(at(12, 28, 20, 0)) is True
    assert in_quiet_hours(at(12, 28, 23, 59)) is True
    assert in_quiet_hours(at(12, 29, 0, 0)) is True
    assert in_quiet_hours(at(12, 29, 3, 59)) is True
    assert in_quiet_hours(at(12, 29, 4, 0)) is False
    assert in_quiet_hours(at(12, 29, 12, 0)) is False


def test_quiet_info_reports_window_and_next_change():
    info = quiet_info(at(12, 28, 21, 0))
    assert info["quiet_now"] is True
    assert info["window"] == "20:00–04:00"
    assert info["quiet_start"] == "20:00"
    assert info["quiet_end"] == "04:00"
    assert info["seconds_to_change"] == 7 * 3600
    assert info["next_change"].startswith("2026-12-29T04:00")

    day = quiet_info(at(12, 28, 12, 0))
    assert day["quiet_now"] is False
    assert day["seconds_to_change"] == 8 * 3600
    assert day["next_change"].startswith("2026-12-28T20:00")


def test_quiet_period_key_groups_evening_and_early_morning():
    assert quiet_period_key(at(12, 28, 21, 0)) == "2026-12-29"
    assert quiet_period_key(at(12, 29, 3, 30)) == "2026-12-29"
    assert quiet_period_key(at(12, 29, 20, 0)) == "2026-12-30"


class FakeMicStream:
    def __init__(self):
        self.closed = False

    def read(self, frames, exception_on_overflow=False):
        time.sleep(0.004)
        return b"\x00\x00" * frames

    def stop_stream(self):
        pass

    def close(self):
        self.closed = True


class FakeMicPA:
    def __init__(self):
        self.stream = FakeMicStream()

    def open(self, **kwargs):
        return self.stream


class FakeMicClient:
    def __init__(self):
        self.received = threading.Event()
        self.chunks = []
        self.errors = []

    def on_chunk(self, data):
        self.chunks.append(data)
        self.received.set()

    def on_error(self, message):
        self.errors.append(message)

    def on_detection(self, event):
        pass


def wait_until(pred, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def make_quiet_hub(monkeypatch, clock):
    pa = FakeMicPA()
    monkeypatch.setattr(audio_io, "_get_pa", lambda: pa)
    hub = MicHub(quiet_guard=in_quiet_hours, now_fn=lambda: clock[0])
    return hub, pa


def cleanup_hub(hub):
    with hub._lock:
        hub._running = False
        if hub._run_event is not None:
            hub._run_event.clear()
        thread = hub._thread
    if thread is not None:
        thread.join(timeout=1.5)


def test_mic_hub_stays_off_during_quiet_unless_manually_opened(monkeypatch):
    clock = [at(12, 28, 21, 0)]
    hub, pa = make_quiet_hub(monkeypatch, clock)
    try:
        hub.ensure_started()
        time.sleep(0.05)
        assert hub.status()["running"] is False

        auto_client = FakeMicClient()
        hub.add_client(auto_client)
        time.sleep(0.05)
        assert hub.status()["running"] is False
        assert not auto_client.chunks

        manual_client = FakeMicClient()
        hub.add_client(manual_client, manual=True)
        assert manual_client.received.wait(1.5)
        assert hub.status()["running"] is True
        assert hub.status()["manual"] is True

        hub.remove_client(manual_client)
        assert wait_until(lambda: not hub.status()["running"])
        assert wait_until(lambda: pa.stream.closed)
    finally:
        cleanup_hub(hub)


def test_mic_hub_auto_resumes_at_four_and_stops_at_twenty(monkeypatch):
    clock = [at(12, 29, 3, 59)]
    hub, pa = make_quiet_hub(monkeypatch, clock)
    try:
        hub.ensure_started()
        time.sleep(0.05)
        assert hub.status()["running"] is False

        clock[0] = at(12, 29, 4, 0)
        hub.ensure_started()
        assert wait_until(lambda: hub.status()["running"] is True)
        client = FakeMicClient()
        hub.add_client(client)
        assert client.received.wait(1.5)

        clock[0] = at(12, 29, 20, 0)
        hub.ensure_started()
        assert wait_until(lambda: not hub.status()["running"])
        assert wait_until(lambda: pa.stream.closed)

        clock[0] = at(12, 30, 4, 0)
        hub.ensure_started()
        assert wait_until(lambda: hub.status()["running"] is True)
    finally:
        cleanup_hub(hub)


def test_manual_override_does_not_leak_to_next_quiet_period(monkeypatch):
    clock = [at(12, 28, 21, 0)]
    hub, pa = make_quiet_hub(monkeypatch, clock)
    try:
        client = FakeMicClient()
        hub.add_client(client, manual=True)
        assert client.received.wait(1.5)

        clock[0] = at(12, 29, 4, 5)
        hub.ensure_started()
        assert hub.status()["running"] is True

        clock[0] = at(12, 29, 20, 5)
        hub.ensure_started()
        assert wait_until(lambda: not hub.status()["running"])
        assert wait_until(lambda: pa.stream.closed)
    finally:
        cleanup_hub(hub)
