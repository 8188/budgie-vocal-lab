import os
import sys
import threading
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

import audio_io  # noqa: E402
from audio_io import (  # noqa: E402
    PLAYBACK_CHANNELS,
    SAMPLE_RATE,
    MicHub,
    TalkbackHub,
    decode_for_playback,
    mic_hub,
)

SAMPLE = os.path.join(ROOT, "resources", "sounds", "Budgie Sounds 1_0.wav")


def test_decode_for_playback_stereo_pcm16_at_48k():
    with open(SAMPLE, "rb") as f:
        pcm, frames, duration_s = decode_for_playback(f.read())
    assert len(pcm) == frames * PLAYBACK_CHANNELS * 2
    assert abs(duration_s - 8.44) < 0.05
    assert abs(frames / SAMPLE_RATE - duration_s) < 1e-6
    stereo = np.frombuffer(pcm, dtype="<i2").reshape(-1, PLAYBACK_CHANNELS)
    assert np.array_equal(stereo[:, 0], stereo[:, 1])
    assert 0 < np.abs(stereo).max() <= 32767


class FakeStream:
    def __init__(self):
        self.writes = []
        self.closed = False
        self.lock = threading.Lock()
        self.wrote = threading.Event()

    def write(self, data):
        with self.lock:
            self.writes.append(data)
        self.wrote.set()

    def stop_stream(self):
        pass

    def close(self):
        self.closed = True


class FakePlayer:
    def __init__(self):
        self.stopped = False
        self.waited = False

    def stop(self):
        self.stopped = True
        return {"playing": False}

    def wait_stopped(self, timeout=0.6):
        self.waited = True
        return True


def test_talkback_hub_streams_single_client_and_releases_output():
    stream = FakeStream()
    player = FakePlayer()
    hub = TalkbackHub(player, stream_factory=lambda: stream)
    assert hub.status() == {"active": False, "sample_rate": 16000, "error": None}

    ok, err = hub.acquire("client-a")
    assert ok and err is None
    assert player.stopped and player.waited
    assert hub.status()["active"] is True
    assert hub.is_active() is True

    ok2, err2 = hub.acquire("client-b")
    assert ok2 is False and "对讲" in err2
    assert hub.push("client-b", b"\x00\x00" * 512) is False

    chunk = b"\x01\x02" * 512
    assert hub.push("client-a", chunk) is True
    assert hub.push("client-a", b"\x00") is False
    assert stream.wrote.wait(1.0)
    assert chunk in stream.writes

    hub.release("client-a")
    assert hub.status()["active"] is False
    assert stream.closed is True
    assert hub.push("client-a", chunk) is False


def test_talkback_hub_reports_open_failure():
    hub = TalkbackHub(FakePlayer(), stream_factory=lambda: (_ for _ in ()).throw(RuntimeError("device busy")))
    ok, err = hub.acquire("client-a")
    assert ok is False
    assert "device busy" in err
    assert hub.status()["active"] is False
    assert "device busy" in hub.status()["error"]


def test_mic_hub_talkback_flag_toggles():
    assert mic_hub.status()["talkback"] is False
    mic_hub.set_talkback_active(True)
    try:
        assert mic_hub.status()["talkback"] is True
    finally:
        mic_hub.set_talkback_active(False)
    assert mic_hub.status()["talkback"] is False


class FakeMicStream:
    def __init__(self):
        self.closed = False

    def read(self, frames, exception_on_overflow=False):
        time.sleep(0.002)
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


class CountingAnalyzer:
    def __init__(self):
        self.pushed = 0

    def reset(self):
        pass

    def push_pcm16(self, data):
        self.pushed += 1
        return None


def test_mic_hub_keeps_monitor_broadcast_during_talkback(monkeypatch):
    pa = FakeMicPA()
    monkeypatch.setattr(audio_io, "_get_pa", lambda: pa)
    hub = MicHub()
    analyzer = CountingAnalyzer()
    hub._analyzer = analyzer
    hub.set_talkback_active(True)
    client = FakeMicClient()
    hub.add_client(client)
    try:
        assert client.received.wait(2.0)
        time.sleep(0.03)
        assert client.chunks and not client.errors
        assert analyzer.pushed == 0
    finally:
        with hub._lock:
            hub._running = False
        if hub._thread is not None:
            hub._thread.join(timeout=1.5)
    assert pa.stream.closed is True
