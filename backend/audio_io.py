"""树莓派音频设备封装：WM8960 扬声器播放与麦克风采集。"""

from __future__ import annotations

import threading
import time

import numpy as np

from analysis.audio import decode_wav

try:
    import pyaudio
except Exception:
    pyaudio = None

SAMPLE_RATE = 48000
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
    """单个采集线程向所有 WebSocket 客户端分发麦克风 PCM。

    client 需要提供 on_chunk(bytes) 和 on_error(str)，二者可能在采集线程中被调用。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._clients: set = set()
        self._thread = None
        self._error = None

    def status(self) -> dict:
        with self._lock:
            return {"clients": len(self._clients), "error": self._error}

    def add_client(self, client) -> None:
        with self._lock:
            self._clients.add(client)
            self._error = None
            self._ensure_thread_locked()

    def remove_client(self, client) -> None:
        with self._lock:
            self._clients.discard(client)

    def _ensure_thread_locked(self) -> None:
        if self._clients and (self._thread is None or not self._thread.is_alive()):
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def _run(self) -> None:
        stream = None
        failed = False
        try:
            pa = _get_pa()
            with _open_lock:
                stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=1,
                    rate=SAMPLE_RATE,
                    input=True,
                    frames_per_buffer=CHUNK_FRAMES,
                )
            # 丢弃刚打开设备时的启动瞬态，避免把爆音当成叫声
            for _ in range(12):
                stream.read(CHUNK_FRAMES, exception_on_overflow=False)
            while True:
                with self._lock:
                    if not self._clients:
                        break
                    clients = list(self._clients)
                data = stream.read(CHUNK_FRAMES, exception_on_overflow=False)
                for client in clients:
                    try:
                        client.on_chunk(data)
                    except Exception:
                        pass
        except Exception as e:
            failed = True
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
                if not failed:
                    self._ensure_thread_locked()


player = AudioPlayer()
mic_hub = MicHub()
