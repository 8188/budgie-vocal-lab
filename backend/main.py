from __future__ import annotations

import asyncio
import json
import os
import re
import wave

import aiofiles
import tornado.ioloop
import tornado.web
import tornado.websocket
from tornado.ioloop import PeriodicCallback
from tornado.web import RequestHandler

from analysis import analyze_recording, analyze_wav_bytes, load_audio
from audio_io import (
    MIC_SAMPLE_RATE,
    TALK_SAMPLE_RATE,
    decode_for_playback,
    mic_hub,
    player,
    talkback_hub,
)
from clips import CLIP_LABELS, ClipStore, clip_mime_type
from quiet_hours import quiet_info
from stats import DEFAULT_PRICE_PER_KWH, DailyStatsStore, PowerMonitor
from system_monitor import ServerHealthTracker, SystemMonitor

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOUND_DIR = os.path.join(BASE_DIR, "resources", "sounds")
TEACH_DIR = os.path.join(BASE_DIR, "resources", "teach")
STATS_DIR = os.path.join(BASE_DIR, "data", "stats")
CLIP_DIR = os.path.join(BASE_DIR, "data", "clips")
SERVER_HEALTH_PATH = os.path.join(BASE_DIR, "data", "server_health.json")
SOUND_ID_RE = re.compile(r"^[0-9A-Za-z_\-]+$")
MAX_UPLOAD_BYTES = 40 * 1024 * 1024

TEACH_CATALOG = [
    {
        "id": "talk_nihaoya",
        "file": "talk_nihaoya.wav",
        "title": "你好呀",
        "note": "中文童声 · 单句循环",
        "source": "Microsoft Edge 神经语音（云夏 · 卡通童声）",
    },
    {
        "id": "talk_gongxifacai",
        "file": "talk_gongxifacai.wav",
        "title": "恭喜发财",
        "note": "中文童声 · 单句循环",
        "source": "Microsoft Edge 神经语音（云夏 · 卡通童声）",
    },
    {
        "id": "talk_qianyuqianxun",
        "file": "talk_qianyuqianxun.wav",
        "title": "千与千寻",
        "note": "中文童声 · 单句循环",
        "source": "Microsoft Edge 神经语音（云夏 · 卡通童声）",
    },
    {
        "id": "talk_woaini",
        "file": "talk_woaini.wav",
        "title": "我爱你",
        "note": "中文童声 · 单句循环",
        "source": "Microsoft Edge 神经语音（云夏 · 卡通童声）",
    },
]

stats_store = DailyStatsStore(STATS_DIR)
power_monitor = PowerMonitor(stats_store, player)
clip_store = ClipStore(CLIP_DIR)
system_monitor = SystemMonitor()
server_health = ServerHealthTracker(SERVER_HEALTH_PATH)


def dir_bytes(path: str, suffix: str = ".wav") -> int:
    if not os.path.isdir(path):
        return 0
    total = 0
    for name in os.listdir(path):
        full = os.path.join(path, name)
        if name.endswith(suffix) and os.path.isfile(full):
            total += os.path.getsize(full)
    return total


def sound_path(sound_id: str) -> str | None:
    if not SOUND_ID_RE.match(sound_id):
        return None
    for item in TEACH_CATALOG:
        if item["id"] == sound_id:
            return os.path.join(TEACH_DIR, item["file"])
    return os.path.join(SOUND_DIR, f"Budgie Sounds {sound_id}.wav")


def wav_duration(path: str) -> float | None:
    try:
        with wave.open(path, "rb") as w:
            return round(w.getnframes() / w.getframerate(), 2)
    except Exception:
        return None


def write_json(handler: RequestHandler, payload: dict, status: int = 200):
    handler.set_status(status)
    handler.set_header("Content-Type", "application/json; charset=utf-8")
    handler.finish(json.dumps(payload, ensure_ascii=False))


class SoundHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "x-requested-with")
        self.set_header("Access-Control-Allow-Methods", "GET, OPTIONS")

    def options(self, sound_id):
        self.set_status(204)
        self.finish()

    async def get(self, sound_id):
        try:
            path = sound_path(sound_id)
            if path is None or not os.path.exists(path):
                self.set_status(404)
                return self.finish({"error": "Sound file not found"})

            self.set_header("Content-Type", "audio/wav")
            async with aiofiles.open(path, mode="rb") as f:
                content = await f.read()
                self.write(content)
        except Exception as e:
            self.set_status(500)
            self.finish({"error": str(e)})


class SoundsHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")

    async def get(self):
        items = []
        if os.path.isdir(SOUND_DIR):
            for name in sorted(os.listdir(SOUND_DIR)):
                m = re.match(r"^Budgie Sounds (.+)\.wav$", name)
                if m:
                    path = os.path.join(SOUND_DIR, name)
                    items.append(
                        {
                            "id": m.group(1),
                            "file": name,
                            "duration_s": wav_duration(path),
                            "kind": "sample",
                            "title": f"样本 {m.group(1)}",
                        }
                    )
        for meta in TEACH_CATALOG:
            path = os.path.join(TEACH_DIR, meta["file"])
            if os.path.exists(path):
                items.append(
                    {
                        "id": meta["id"],
                        "file": meta["file"],
                        "duration_s": wav_duration(path),
                        "kind": "teach",
                        "title": meta["title"],
                        "note": meta["note"],
                        "source": meta["source"],
                    }
                )
        write_json(self, {"sounds": items})


class PlayHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "Content-Type")
        self.set_header("Access-Control-Allow-Methods", "POST, OPTIONS")

    def options(self):
        self.set_status(204)
        self.finish()

    async def post(self):
        try:
            payload = json.loads(self.request.body or b"{}")
        except (ValueError, UnicodeDecodeError):
            return write_json(self, {"error": "请求格式错误"}, 400)
        if not isinstance(payload, dict):
            return write_json(self, {"error": "请求格式错误"}, 400)
        if talkback_hub.is_active():
            return write_json(self, {"error": "正在语音对讲，请先结束对讲再播放"}, 409)
        sound_id = str(payload.get("sound_id", ""))
        loop = bool(payload.get("loop", False))
        path = sound_path(sound_id)
        if path is None or not os.path.exists(path):
            return write_json(self, {"error": "未找到指定的声音文件"}, 404)
        loop_ = asyncio.get_running_loop()
        try:
            async with aiofiles.open(path, "rb") as f:
                raw = await f.read()
            pcm, _, duration_s = await loop_.run_in_executor(None, decode_for_playback, raw)
            result = await loop_.run_in_executor(None, player.play, sound_id, pcm, duration_s, loop)
        except Exception as e:
            return write_json(self, {"error": f"播放失败: {e}"}, 500)
        if not result.get("ok"):
            return write_json(self, {"error": f"播放失败: {result.get('error')}"}, 500)
        result.pop("ok", None)
        write_json(self, result)


class StopHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "Content-Type")
        self.set_header("Access-Control-Allow-Methods", "POST, OPTIONS")

    def options(self):
        self.set_status(204)
        self.finish()

    async def post(self):
        await asyncio.get_running_loop().run_in_executor(None, player.stop)
        write_json(self, player.status())


class StatusHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")

    async def get(self):
        write_json(
            self,
            {
                **player.status(),
                "mic": mic_hub.status(),
                "talkback": talkback_hub.status(),
                "quiet": quiet_info(),
            },
        )


class AnalyzeHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "Content-Type")
        self.set_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def options(self):
        self.set_status(204)
        self.finish()

    async def get(self):
        clip_id = self.get_query_argument("clip_id", "")
        if clip_id:
            found = clip_store.get(clip_id)
            if found is None:
                return write_json(self, {"error": "未找到指定的录音片段"}, 404)
            _, path = found
        else:
            sound_id = self.get_query_argument("sound_id", "")
            path = sound_path(sound_id) if sound_id else None
            if path is None or not os.path.exists(path):
                return write_json(self, {"error": "未找到指定的声音文件"}, 404)
        loop = asyncio.get_running_loop()
        try:
            x, sr = await loop.run_in_executor(None, load_audio, path)
            result = await loop.run_in_executor(None, analyze_recording, x, sr)
        except Exception as e:
            return write_json(self, {"error": f"分析失败: {e}"}, 500)
        write_json(self, result)

    async def post(self):
        body = self.request.body
        if not body:
            return write_json(self, {"error": "请求体为空，需要上传 WAV 文件"}, 400)
        if len(body) > MAX_UPLOAD_BYTES:
            return write_json(self, {"error": "WAV 文件过大（上限 40MB）"}, 413)
        loop = asyncio.get_running_loop()
        try:
            result = await loop.run_in_executor(None, analyze_wav_bytes, body)
        except ValueError as e:
            return write_json(self, {"error": f"无法解析音频: {e}"}, 400)
        except Exception as e:
            return write_json(self, {"error": f"分析失败: {e}"}, 500)
        write_json(self, result)


class MicWebSocket(tornado.websocket.WebSocketHandler):
    """把树莓派麦克风 PCM 推给浏览器；检测事件由常驻分析器统一广播。"""

    def check_origin(self, origin):
        return True

    def open(self):
        self._closed = False
        self._loop = tornado.ioloop.IOLoop.current()
        self.wants_detection = self.get_query_argument("analyze", "0") in ("1", "true", "yes")
        self.manual = self.get_query_argument("manual", "0") in ("1", "true", "yes")
        self._send_json(
            {
                "kind": "hello",
                "sample_rate": MIC_SAMPLE_RATE,
                "channels": 1,
                "analyze": True,
                "quiet": quiet_info(),
            }
        )
        mic_hub.add_client(self, manual=self.manual)

    # 以下两个方法由采集线程调用，通过 IOLoop 回到主线程发送
    def on_chunk(self, data: bytes):
        if not self._closed:
            self._loop.add_callback(self._handle_chunk, data)

    def on_error(self, message: str):
        if not self._closed:
            self._loop.add_callback(self._handle_error, message)

    def on_detection(self, event: dict):
        if self.wants_detection and not self._closed:
            self._send_json(event)

    def _send_json(self, payload: dict):
        try:
            self.write_message(json.dumps(payload, ensure_ascii=False))
        except tornado.websocket.WebSocketClosedError:
            self._closed = True

    def _handle_chunk(self, data: bytes):
        if self._closed:
            return
        try:
            self.write_message(data, binary=True)
        except tornado.websocket.WebSocketClosedError:
            self._closed = True

    def _handle_error(self, message: str):
        if not self._closed:
            self._send_json({"kind": "error", "message": message})

    def on_message(self, message):
        if message == "reset":
            mic_hub.reset_analyzer()

    def on_close(self):
        self._closed = True
        mic_hub.remove_client(self)


class TalkWebSocket(tornado.websocket.WebSocketHandler):
    """浏览器麦克风 PCM（16kHz 单声道 int16）→ 树莓派扬声器。"""

    def check_origin(self, origin):
        return True

    async def open(self):
        self._closed = False
        self._acquired = False
        self._loop = tornado.ioloop.IOLoop.current()
        loop = asyncio.get_running_loop()
        ok, err = await loop.run_in_executor(None, talkback_hub.acquire, self)
        if not ok:
            self._send_json({"kind": "error", "message": err or "无法启动对讲"})
            try:
                self.close()
            except Exception:
                pass
            return
        self._acquired = True
        mic_hub.set_talkback_active(True)
        self._send_json(
            {"kind": "hello", "sample_rate": TALK_SAMPLE_RATE, "channels": 1}
        )

    def _send_json(self, payload: dict):
        try:
            self.write_message(json.dumps(payload, ensure_ascii=False))
        except tornado.websocket.WebSocketClosedError:
            self._closed = True

    def on_message(self, message):
        if self._closed or not self._acquired:
            return
        if isinstance(message, (bytes, bytearray)):
            if len(message) <= 32768:
                talkback_hub.push(self, bytes(message))

    def on_close(self):
        self._closed = True
        if not self._acquired:
            return
        self._acquired = False
        try:
            talkback_hub.release(self)
        except Exception:
            pass
        mic_hub.set_talkback_active(False)
        # 给扬声器尾音一点衰减时间，避免对讲结束时把回声录进统计
        mic_hub.pause_for(0.4)


class SystemHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")

    async def get(self):
        try:
            payload = await asyncio.get_running_loop().run_in_executor(
                None, system_monitor.snapshot
            )
            payload["server_health"] = server_health.status()
        except Exception as e:
            return write_json(self, {"error": f"读取系统状态失败: {e}"}, 500)
        write_json(self, payload)


class StatsHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")

    async def get(self):
        day = self.get_query_argument("date", "")
        start = self.get_query_argument("start", "")
        end = self.get_query_argument("end", "")
        price_raw = self.get_query_argument("price", str(DEFAULT_PRICE_PER_KWH))
        for value in (day, start, end):
            if value and not re.match(r"^\d{4}-\d{2}-\d{2}$", value):
                return write_json(self, {"error": "日期格式应为 YYYY-MM-DD"}, 400)
        try:
            price = float(price_raw)
        except ValueError:
            return write_json(self, {"error": "电价应为数字"}, 400)
        if not (0.0 <= price <= 20.0):
            return write_json(self, {"error": "电价应在 0~20 元/千瓦时之间"}, 400)
        if day:
            start = end = day
        try:
            payload = stats_store.range_summary(start or None, end or None, price_per_kwh=price)
        except ValueError as e:
            return write_json(self, {"error": str(e)}, 400)
        except Exception as e:
            return write_json(self, {"error": f"读取统计失败: {e}"}, 500)
        write_json(self, payload)


class ClipsHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")

    async def get(self):
        try:
            payload = clip_store.summary(limit=0)
        except Exception as e:
            return write_json(self, {"error": f"读取录音列表失败: {e}"}, 500)
        library_bytes = dir_bytes(SOUND_DIR) + dir_bytes(TEACH_DIR)
        payload["library_bytes"] = library_bytes
        payload["total_audio_bytes"] = payload["total_bytes"] + library_bytes
        write_json(self, payload)


def _mark_clip_and_stats(clip_id: str, label: str | None) -> dict | None:
    meta = clip_store.mark(clip_id, label)
    if meta is not None:
        if label == "not_bird":
            excluded, reason = True, "non_bird"
        elif label == "other_bird":
            excluded, reason = True, "other_bird"
        else:
            excluded, reason = False, None
        stats_store.update_events_for_clips([meta], excluded=excluded, reason=reason)
    return meta


def _delete_clips_and_stats(ids: list[str]) -> list[str]:
    metas = []
    for clip_id in ids:
        found = clip_store.get(clip_id)
        if found is not None:
            metas.append(found[0])
    deleted = clip_store.delete_many(ids)
    deleted_set = set(deleted)
    metas = [m for m in metas if m.get("id") in deleted_set]
    if metas:
        stats_store.update_events_for_clips(metas, excluded=True, reason="deleted")
    return deleted


class ClipMarkHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "Content-Type")
        self.set_header("Access-Control-Allow-Methods", "POST, OPTIONS")

    def options(self):
        self.set_status(204)
        self.finish()

    async def post(self):
        try:
            payload = json.loads(self.request.body or b"{}")
        except (ValueError, UnicodeDecodeError):
            return write_json(self, {"error": "请求格式错误"}, 400)
        if not isinstance(payload, dict):
            return write_json(self, {"error": "请求格式错误"}, 400)
        clip_id = payload.get("clip_id")
        if not isinstance(clip_id, str) or not clip_id:
            return write_json(self, {"error": "缺少录音 ID"}, 400)
        label = payload.get("label")
        if label not in (None, "") and label not in CLIP_LABELS:
            return write_json(self, {"error": "标记只能是虎皮鹦鹉、其他鸟、非鸟叫或清除"}, 400)
        try:
            meta = await asyncio.get_running_loop().run_in_executor(
                None, _mark_clip_and_stats, clip_id, label or None
            )
        except Exception as e:
            return write_json(self, {"error": f"保存标记失败: {e}"}, 500)
        if meta is None:
            return write_json(self, {"error": "未找到指定的录音片段"}, 404)
        write_json(self, {"ok": True, "clip": meta})


class ClipNoteHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "Content-Type")
        self.set_header("Access-Control-Allow-Methods", "POST, OPTIONS")

    def options(self):
        self.set_status(204)
        self.finish()

    async def post(self):
        try:
            payload = json.loads(self.request.body or b"{}")
        except (ValueError, UnicodeDecodeError):
            return write_json(self, {"error": "请求格式错误"}, 400)
        if not isinstance(payload, dict):
            return write_json(self, {"error": "请求格式错误"}, 400)
        clip_id = payload.get("clip_id")
        if not isinstance(clip_id, str) or not clip_id:
            return write_json(self, {"error": "缺少录音 ID"}, 400)
        note = payload.get("note")
        try:
            meta = await asyncio.get_running_loop().run_in_executor(
                None, clip_store.set_note, clip_id, note
            )
        except ValueError as e:
            return write_json(self, {"error": str(e)}, 400)
        except Exception as e:
            return write_json(self, {"error": f"保存注释失败: {e}"}, 500)
        if meta is None:
            return write_json(self, {"error": "未找到指定的录音片段"}, 404)
        write_json(self, {"ok": True, "clip": meta})


class ClipsDeleteHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "Content-Type")
        self.set_header("Access-Control-Allow-Methods", "POST, OPTIONS")

    def options(self):
        self.set_status(204)
        self.finish()

    async def post(self):
        try:
            payload = json.loads(self.request.body or b"{}")
        except (ValueError, UnicodeDecodeError):
            return write_json(self, {"error": "请求格式错误"}, 400)
        if not isinstance(payload, dict):
            return write_json(self, {"error": "请求格式错误"}, 400)
        ids = payload.get("ids")
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids):
            return write_json(self, {"error": "请选择要删除的录音"}, 400)
        if len(ids) > 1000:
            return write_json(self, {"error": "一次最多删除 1000 段录音"}, 400)
        try:
            deleted = await asyncio.get_running_loop().run_in_executor(
                None, _delete_clips_and_stats, ids
            )
        except Exception as e:
            return write_json(self, {"error": f"删除录音失败: {e}"}, 500)
        write_json(self, {"ok": True, "deleted": deleted, "count": len(clip_store.summary(limit=0)["clips"])})


class ClipAudioHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")

    async def get(self):
        clip_id = self.get_query_argument("clip_id", "")
        found = clip_store.get(clip_id)
        if found is None:
            return write_json(self, {"error": "未找到指定的录音片段"}, 404)
        _, path = found
        try:
            self.set_header("Content-Type", clip_mime_type(path))
            self.set_header("Cache-Control", "no-store")
            async with aiofiles.open(path, "rb") as f:
                content = await f.read()
                self.write(content)
        except Exception as e:
            write_json(self, {"error": f"读取录音失败: {e}"}, 500)


class MonitorPauseHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "Content-Type")
        self.set_header("Access-Control-Allow-Methods", "POST, OPTIONS")

    def options(self):
        self.set_status(204)
        self.finish()

    async def post(self):
        try:
            payload = json.loads(self.request.body or b"{}")
        except (ValueError, UnicodeDecodeError):
            return write_json(self, {"error": "请求格式错误"}, 400)
        if not isinstance(payload, dict):
            return write_json(self, {"error": "请求格式错误"}, 400)
        try:
            seconds = float(payload.get("seconds", 0))
        except (TypeError, ValueError):
            return write_json(self, {"error": "seconds 应为数字"}, 400)
        seconds = max(0.0, min(seconds, 30.0))
        await asyncio.get_running_loop().run_in_executor(None, mic_hub.pause_for, seconds)
        write_json(self, {"ok": True, "paused_s": seconds})


def process_detection(event: dict, clip_pcm: bytes | None = None):
    if clip_pcm:
        try:
            clip = clip_store.save_pcm16(clip_pcm, MIC_SAMPLE_RATE, event)
            if clip:
                event["clip"] = clip
        except Exception as e:
            print(f"保存叫声录音失败: {e}")
    try:
        stats_store.record_event(event)
    except Exception as e:
        print(f"记录每日统计失败: {e}")
    mic_hub.broadcast_detection(event)


class IndexHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "x-requested-with")
        self.set_header("Content-Type", "text/html; charset=UTF-8")
        self.set_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.set_header("Pragma", "no-cache")

    async def get(self):
        try:
            index_path = os.path.join(BASE_DIR, "frontend", "index.html")
            async with aiofiles.open(index_path, mode="r", encoding="utf-8") as f:
                content = await f.read()
                self.write(content)
        except Exception as e:
            self.set_status(500)
            self.finish({"error": str(e)})


def make_app():
    frontend_dir = os.path.join(BASE_DIR, "frontend")
    resources_dir = os.path.join(BASE_DIR, "resources")

    settings = {
        "static_path": frontend_dir,
    }

    return tornado.web.Application(
        [
            (r"/", IndexHandler),
            (r"/sound/(.+)", SoundHandler),
            (r"/api/sounds", SoundsHandler),
            (r"/api/play", PlayHandler),
            (r"/api/stop", StopHandler),
            (r"/api/status", StatusHandler),
            (r"/api/analyze", AnalyzeHandler),
            (r"/api/stats", StatsHandler),
            (r"/api/system", SystemHandler),
            (r"/api/clips", ClipsHandler),
            (r"/api/clips/audio", ClipAudioHandler),
            (r"/api/clips/mark", ClipMarkHandler),
            (r"/api/clips/note", ClipNoteHandler),
            (r"/api/clips/delete", ClipsDeleteHandler),
            (r"/api/monitor/pause", MonitorPauseHandler),
            (r"/ws/mic", MicWebSocket),
            (r"/ws/talk", TalkWebSocket),
            (r"/js/(.*)", tornado.web.StaticFileHandler, {"path": os.path.join(frontend_dir, "js")}),
            (r"/css/(.*)", tornado.web.StaticFileHandler, {"path": os.path.join(frontend_dir, "css")}),
            (r"/resources/(.*)", tornado.web.StaticFileHandler, {"path": resources_dir}),
        ],
        **settings,
    )


async def init_app():
    app = make_app()
    app.listen(8888)
    loop = tornado.ioloop.IOLoop.current()
    mic_hub.set_detection_handler(
        lambda event, clip_pcm=None: loop.add_callback(process_detection, event, clip_pcm)
    )
    mic_hub.ensure_started()
    PeriodicCallback(mic_hub.ensure_started, 2000).start()
    system_monitor.prime()
    power_monitor.sample()
    PeriodicCallback(power_monitor.sample, 10000).start()
    print("Server running on http://0.0.0.0:8888")


if __name__ == "__main__":
    tornado.ioloop.IOLoop.current().run_sync(init_app)
    tornado.ioloop.IOLoop.current().start()
