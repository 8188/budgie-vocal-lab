"""树莓派音频设备封装：WM8960 扬声器播放与麦克风采集。"""

from __future__ import annotations

import threading
import time
from collections import deque

import numpy as np

from analysis.audio import decode_wav
from analysis.classify import RECORDABLE_STATES
from analysis.service import LiveAnalyzer
from clips import slice_clip_pcm

try:
    import pyaudio
except Exception:
    pyaudio = None

SAMPLE_RATE = 48000
# WM8960 在 48kHz 单声道采集时会持续占满一个 CPU 核；44.1kHz 采集只需约 8%
MIC_SAMPLE_RATE = 44100
MIC_BUFFER_CHUNKS = 120
PLAYBACK_CHANNELS = 2
CHUNK_FRAMES = 1024

_open_lock = threading.Lock()
_pa = None


def _get_pa():
    global _pa
    if pyaudio is None:
        raise RuntimeError("PyAudio 不可用，无法访问音频设备")
    if _pa is None:
        _pa = pyaudio.PyAudio()
    return _pa


def decode_for_playback(data: bytes) -> tuple[bytes, int, float]:
    """把 WAV 解码为 48kHz 立体声 int16 PCM，返回 (pcm, 帧数, 时长秒)。"""
    x, _ = decode_wav(data, target_sr=SAMPLE_RATE)
    pcm16 = (np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2")
    stereo = np.repeat(pcm16, PLAYBACK_CHANNELS).tobytes()
    return stereo, int(pcm16.size), pcm16.size / SAMPLE_RATE


def _open_output_stream():
    pa = _get_pa()
    with _open_lock:
        return pa.open(
            format=pyaudio.paInt16,
            channels=PLAYBACK_CHANNELS,
            rate=SAMPLE_RATE,
            output=True,
            frames_per_buffer=CHUNK_FRAMES,
        )


class AudioPlayer:
    """单路扬声器播放：同一时刻只播一个声音，支持循环和停止。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._gen = 0
        self._playing = False
        self._sound_id = None
        self._loop = False
        self._duration_s = 0.0
        self._started_at = 0.0
        self._error = None

    def status(self) -> dict:
        with self._lock:
            position_s = None
            if self._playing and self._duration_s > 0:
                elapsed = max(0.0, time.monotonic() - self._started_at)
                position_s = elapsed % self._duration_s if self._loop else min(elapsed, self._duration_s)
            return {
                "playing": self._playing,
                "sound_id": self._sound_id,
                "loop": self._loop,
                "duration_s": round(self._duration_s, 2),
                "position_s": round(position_s, 2) if position_s is not None else None,
                "error": self._error,
            }

    def play(self, sound_id: str, pcm: bytes, duration_s: float, loop: bool) -> dict:
        try:
            stream = _open_output_stream()
        except Exception as e:
            return {"ok": False, "error": str(e)}
        stop_event = threading.Event()
        with self._lock:
            self._gen += 1
            gen = self._gen
            self._stop_event.set()
            self._stop_event = stop_event
            self._playing = True
            self._sound_id = sound_id
            self._loop = loop
            self._duration_s = duration_s
            self._started_at = time.monotonic()
            self._error = None
            threading.Thread(
                target=self._run, args=(gen, stream, pcm, loop, stop_event), daemon=True
            ).start()
        return {"ok": True, **self.status()}

    def stop(self) -> dict:
        with self._lock:
            self._stop_event.set()
            self._playing = False
            self._sound_id = None
            self._loop = False
        return self.status()

    def _run(self, gen: int, stream, pcm: bytes, loop: bool, stop_event: threading.Event):
        frame_bytes = CHUNK_FRAMES * PLAYBACK_CHANNELS * 2
        try:
            while not stop_event.is_set():
                for i in range(0, len(pcm), frame_bytes):
                    if stop_event.is_set():
                        break
                    stream.write(pcm[i : i + frame_bytes])
                if not loop:
                    break
        except Exception as e:
            with self._lock:
                if gen == self._gen:
                    self._error = str(e)
        finally:
            try:
                stream.stop_stream()
                stream.close()
            except Exception:
                pass
            with self._lock:
                if gen == self._gen:
                    self._playing = False
                    self._sound_id = None
                    self._loop = False


class MicHub:
    """常驻采集线程：向所有 WebSocket 客户端分发麦克风 PCM，并持续用共享分析器检测叫声。

    client 需要提供 on_chunk(bytes)、on_error(str) 和 on_detection(dict)；
    on_chunk/on_error 可能在采集线程中被调用，on_detection 由主线程广播。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._clients: set = set()
        self._thread = None
        self._error = None
        self._running = False
        self._analyzer = LiveAnalyzer(sr=MIC_SAMPLE_RATE)
        self._analyzer_lock = threading.Lock()
        self._recent = deque(maxlen=MIC_BUFFER_CHUNKS)
        self._paused_until = 0.0
        self._on_detection = None

    def status(self) -> dict:
        with self._lock:
            return {
                "clients": len(self._clients),
                "error": self._error,
                "running": self._thread is not None and self._thread.is_alive(),
                "sample_rate": MIC_SAMPLE_RATE,
                "paused": time.monotonic() < self._paused_until,
            }

    def pause_for(self, seconds: float) -> None:
        """临时暂停分析/统计/录音保存（例如浏览器播放录音时），seconds<=0 立即恢复。"""
        with self._lock:
            self._paused_until = time.monotonic() + max(0.0, float(seconds)) if seconds > 0 else 0.0
        with self._analyzer_lock:
            self._analyzer.reset()
            self._recent.clear()

    def set_detection_handler(self, handler) -> None:
        with self._lock:
            self._on_detection = handler

    def add_client(self, client) -> None:
        with self._lock:
            self._clients.add(client)
        self.start()

    def remove_client(self, client) -> None:
        with self._lock:
            self._clients.discard(client)

    def reset_analyzer(self) -> None:
        with self._analyzer_lock:
            self._analyzer.reset()
            self._recent.clear()

    def broadcast_detection(self, event: dict) -> None:
        with self._lock:
            clients = list(self._clients)
        for client in clients:
            try:
                client.on_detection(event)
            except Exception:
                pass

    def start(self) -> None:
        with self._lock:
            self._running = True
            self._ensure_thread_locked()

    def ensure_started(self) -> None:
        with self._lock:
            self._ensure_thread_locked()

    def _ensure_thread_locked(self) -> None:
        if self._running and (self._thread is None or not self._thread.is_alive()):
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def _run(self) -> None:
        stream = None
        try:
            pa = _get_pa()
            with _open_lock:
                stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=1,
                    rate=MIC_SAMPLE_RATE,
                    input=True,
                    frames_per_buffer=CHUNK_FRAMES,
                )
            with self._lock:
                self._error = None
            # 丢弃刚打开设备时的启动瞬态，避免把爆音当成叫声
            for _ in range(12):
                stream.read(CHUNK_FRAMES, exception_on_overflow=False)
            while True:
                with self._lock:
                    if not self._running:
                        break
                    clients = list(self._clients)
                data = stream.read(CHUNK_FRAMES, exception_on_overflow=False)
                for client in clients:
                    try:
                        client.on_chunk(data)
                    except Exception:
                        pass
                # 扬声器播放或浏览器播放录音期间不累计分析，避免把播放出来的声音算成鸟叫
                try:
                    playing = bool(player.status().get("playing"))
                except Exception:
                    playing = False
                with self._lock:
                    paused = time.monotonic() < self._paused_until
                if playing or paused:
                    with self._analyzer_lock:
                        self._analyzer.reset()
                        self._recent.clear()
                    continue
                try:
                    with self._analyzer_lock:
                        self._recent.append(data)
                        event = self._analyzer.push_pcm16(data)
                        clip_pcm = None
                        if event:
                            summary = event.get("result", {}).get("summary", {})
                            if summary.get("state") in RECORDABLE_STATES:
                                utterance_s = max(
                                    0.0,
                                    float(event.get("utterance_end_s", 0.0))
                                    - float(event.get("utterance_start_s", 0.0)),
                                )
                                clip_pcm = slice_clip_pcm(
                                    b"".join(self._recent), MIC_SAMPLE_RATE, utterance_s
                                )
                except Exception:
                    event = None
                    clip_pcm = None
                if event:
                    with self._lock:
                        handler = self._on_detection
                    if handler:
                        try:
                            handler(event, clip_pcm)
                        except Exception:
                            pass
        except Exception as e:
            with self._lock:
                self._error = str(e)
                clients = list(self._clients)
            for client in clients:
                try:
                    client.on_error(str(e))
                except Exception:
                    pass
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None


player = AudioPlayer()
mic_hub = MicHub()
