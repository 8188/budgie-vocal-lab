"""树莓派音频设备封装：WM8960 扬声器播放与麦克风采集。"""

from __future__ import annotations

import queue
import threading
import time
from collections import deque

import numpy as np

from analysis.audio import decode_wav
from analysis.classify import RECORDABLE_STATES
from analysis.service import LiveAnalyzer
from clips import slice_clip_pcm
from quiet_hours import in_quiet_hours, now_cn, quiet_period_key

try:
    import pyaudio
except Exception:
    pyaudio = None

SAMPLE_RATE = 48000
# WM8960 在 48kHz 单声道采集时会持续占满一个 CPU 核；44.1kHz 采集只需约 8%
MIC_SAMPLE_RATE = 44100
# 覆盖最长发声（LiveAnalyzer 上限约 9 秒）及前后留白，避免长段只截到尾部静音
MIC_BUFFER_CHUNKS = 450
PLAYBACK_CHANNELS = 2
CHUNK_FRAMES = 1024
# 实时对讲使用 16kHz 单声道，语音清晰且带宽/CPU 开销低
TALK_SAMPLE_RATE = 16000
TALK_FRAMES_PER_BUFFER = 512
TALK_QUEUE_CHUNKS = 12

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
        self._idle = threading.Event()
        self._idle.set()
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
            self._idle.clear()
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

    def wait_stopped(self, timeout: float = 0.6) -> bool:
        return self._idle.wait(timeout)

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
                    self._idle.set()


class MicHub:
    """常驻采集线程：向所有 WebSocket 客户端分发麦克风 PCM，并持续用共享分析器检测叫声。

    client 需要提供 on_chunk(bytes)、on_error(str) 和 on_detection(dict)；
    on_chunk/on_error 可能在采集线程中被调用，on_detection 由主线程广播。
    """

    def __init__(self, quiet_guard=None, now_fn=None):
        self._lock = threading.Lock()
        self._clients: set = set()
        self._manual_clients: set = set()
        self._thread = None
        self._run_event = None
        self._error = None
        self._running = False
        self._analyzer = LiveAnalyzer(sr=MIC_SAMPLE_RATE)
        self._analyzer_lock = threading.Lock()
        self._recent = deque(maxlen=MIC_BUFFER_CHUNKS)
        self._paused_until = 0.0
        self._talkback_active = False
        self._on_detection = None
        self._quiet_guard = quiet_guard
        self._now_fn = now_fn or now_cn
        self._manual_override_key = None

    def status(self) -> dict:
        with self._lock:
            return {
                "clients": len(self._clients),
                "error": self._error,
                "running": self._thread is not None and self._thread.is_alive(),
                "sample_rate": MIC_SAMPLE_RATE,
                "paused": time.monotonic() < self._paused_until,
                "talkback": self._talkback_active,
                "manual": bool(self._manual_clients),
            }

    def pause_for(self, seconds: float) -> None:
        """临时暂停分析/统计/录音保存（例如浏览器播放录音时），seconds<=0 立即恢复。"""
        with self._lock:
            self._paused_until = time.monotonic() + max(0.0, float(seconds)) if seconds > 0 else 0.0
        with self._analyzer_lock:
            self._analyzer.reset()
            self._recent.clear()

    def set_talkback_active(self, active: bool) -> None:
        """对讲期间暂停后台分析/录音，但仍向浏览器广播麦克风供监听。"""
        with self._lock:
            self._talkback_active = bool(active)
        with self._analyzer_lock:
            self._analyzer.reset()
            self._recent.clear()

    def set_detection_handler(self, handler) -> None:
        with self._lock:
            self._on_detection = handler

    def add_client(self, client, manual: bool = False) -> None:
        with self._lock:
            self._clients.add(client)
            if manual:
                self._manual_clients.add(client)
                current = self._now_fn()
                if self._quiet_guard is not None and self._quiet_guard(current):
                    self._manual_override_key = quiet_period_key(current)
            self._apply_schedule_locked()

    def remove_client(self, client) -> None:
        with self._lock:
            self._clients.discard(client)
            self._manual_clients.discard(client)
            if self._quiet_guard is not None:
                self._apply_schedule_locked()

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

    def ensure_started(self, now=None) -> None:
        with self._lock:
            if self._quiet_guard is not None:
                self._apply_schedule_locked(now)
                return
            self._ensure_thread_locked()

    def _apply_schedule_locked(self, now=None) -> None:
        if self._quiet_guard is None:
            self._running = True
            self._ensure_thread_locked()
            return
        current = now or self._now_fn()
        quiet = bool(self._quiet_guard(current))
        if not quiet:
            self._manual_override_key = None
            self._running = True
            self._ensure_thread_locked()
            return
        key = quiet_period_key(current)
        if self._manual_clients and self._manual_override_key == key:
            self._running = True
            self._ensure_thread_locked()
            return
        self._running = False
        if self._run_event is not None:
            self._run_event.clear()

    def _ensure_thread_locked(self) -> None:
        if not self._running:
            return
        if self._thread is not None and self._thread.is_alive():
            if self._run_event is not None and self._run_event.is_set():
                return
            # 旧线程正在退出，等定时器下一次再拉起，避免同时打开两路麦克风
            return
        run_event = threading.Event()
        run_event.set()
        self._run_event = run_event
        self._thread = threading.Thread(target=self._run, args=(run_event,), daemon=True)
        self._thread.start()

    def _run(self, run_event: threading.Event) -> None:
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
                if not run_event.is_set():
                    break
                stream.read(CHUNK_FRAMES, exception_on_overflow=False)
            while True:
                with self._lock:
                    if not self._running or not run_event.is_set():
                        break
                    clients = list(self._clients)
                data = stream.read(CHUNK_FRAMES, exception_on_overflow=False)
                if not run_event.is_set():
                    break
                for client in clients:
                    try:
                        client.on_chunk(data)
                    except Exception:
                        pass
                # 扬声器播放、对讲或浏览器播放录音期间不累计分析，避免把播放出来的声音算成鸟叫
                try:
                    playing = bool(player.status().get("playing"))
                except Exception:
                    playing = False
                with self._lock:
                    paused = time.monotonic() < self._paused_until
                    talkback_active = self._talkback_active
                if talkback_active or playing or paused:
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
                                    b"".join(self._recent),
                                    MIC_SAMPLE_RATE,
                                    utterance_s,
                                    segments=event.get("result", {}).get("segments"),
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
                    self._run_event = None


def _open_talk_output_stream():
    pa = _get_pa()
    with _open_lock:
        return pa.open(
            format=pyaudio.paInt16,
            channels=1,
            rate=TALK_SAMPLE_RATE,
            output=True,
            frames_per_buffer=TALK_FRAMES_PER_BUFFER,
        )


class TalkbackHub:
    """单路实时对讲：浏览器发来的 16kHz 单声道 PCM 通过独立线程写往扬声器。

    队列满时丢弃最旧数据，优先保证实时性和低延迟；同一时刻只允许一个对讲客户端。
    """

    def __init__(self, audio_player=None, stream_factory=None):
        self._lock = threading.Lock()
        self._client = None
        self._queue = None
        self._stop_event = None
        self._thread = None
        self._error = None
        self._started_at = 0.0
        self._audio_player = audio_player
        self._stream_factory = stream_factory or _open_talk_output_stream

    def status(self) -> dict:
        with self._lock:
            return {
                "active": self._client is not None,
                "sample_rate": TALK_SAMPLE_RATE,
                "error": self._error,
            }

    def is_active(self) -> bool:
        with self._lock:
            return self._client is not None

    def acquire(self, client) -> tuple[bool, str | None]:
        with self._lock:
            if self._client is not None and self._client is not client:
                return False, "已有其他设备正在对讲"
            if self._client is client:
                return True, None
        if self._audio_player is not None:
            try:
                self._audio_player.stop()
                self._audio_player.wait_stopped(0.6)
            except Exception:
                pass
        try:
            stream = self._stream_factory()
        except Exception as e:
            with self._lock:
                self._error = f"无法打开扬声器: {e}"
            return False, self._error
        q = queue.Queue(maxsize=TALK_QUEUE_CHUNKS)
        stop_event = threading.Event()
        with self._lock:
            if self._client is not None and self._client is not client:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
                return False, "已有其他设备正在对讲"
            self._client = client
            self._queue = q
            self._stop_event = stop_event
            self._error = None
            self._started_at = time.monotonic()
            thread = threading.Thread(
                target=self._run, args=(stream, q, stop_event), daemon=True
            )
            self._thread = thread
            thread.start()
        return True, None

    def push(self, client, pcm: bytes) -> bool:
        if not isinstance(pcm, (bytes, bytearray)):
            return False
        pcm = bytes(pcm[: len(pcm) // 2 * 2])
        if len(pcm) < 2 or len(pcm) > 32768:
            return False
        with self._lock:
            if self._client is not client or self._queue is None:
                return False
            q = self._queue
        try:
            q.put_nowait(pcm)
        except queue.Full:
            try:
                q.get_nowait()
            except queue.Empty:
                pass
            try:
                q.put_nowait(pcm)
            except queue.Full:
                return False
        return True

    def release(self, client) -> None:
        with self._lock:
            if self._client is not client:
                return
            self._client = None
            q = self._queue
            stop_event = self._stop_event
            thread = self._thread
            self._queue = None
            self._stop_event = None
            self._thread = None
        if stop_event is not None:
            stop_event.set()
        if q is not None:
            try:
                q.put_nowait(None)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.35)

    def _run(self, stream, q, stop_event: threading.Event):
        try:
            while not stop_event.is_set():
                try:
                    data = q.get(timeout=0.25)
                except queue.Empty:
                    continue
                if data is None or stop_event.is_set():
                    break
                try:
                    stream.write(data)
                except Exception as e:
                    if not stop_event.is_set():
                        with self._lock:
                            self._error = f"扬声器播放失败: {e}"
                    break
        finally:
            try:
                stream.stop_stream()
                stream.close()
            except Exception:
                pass


player = AudioPlayer()
mic_hub = MicHub(quiet_guard=in_quiet_hours, now_fn=now_cn)
talkback_hub = TalkbackHub(player)
