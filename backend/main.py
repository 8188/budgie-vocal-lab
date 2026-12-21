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
from tornado.web import RequestHandler

from analysis import analyze_recording, analyze_wav_bytes, load_wav
from analysis.service import LiveAnalyzer
from audio_io import SAMPLE_RATE, decode_for_playback, mic_hub, player

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOUND_DIR = os.path.join(BASE_DIR, "resources", "sounds")
SOUND_ID_RE = re.compile(r"^[0-9A-Za-z_\-]+$")
MAX_UPLOAD_BYTES = 40 * 1024 * 1024


def sound_path(sound_id: str) -> str | None:
    if not SOUND_ID_RE.match(sound_id):
        return None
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
        write_json(self, {**player.status(), "mic": mic_hub.status()})


class AnalyzeHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "Content-Type")
        self.set_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def options(self):
        self.set_status(204)
        self.finish()

    async def get(self):
        sound_id = self.get_query_argument("sound_id", "")
        path = sound_path(sound_id) if sound_id else None
        if path is None or not os.path.exists(path):
            return write_json(self, {"error": "未找到指定的声音文件"}, 404)
        loop = asyncio.get_running_loop()
        try:
            x, sr = await loop.run_in_executor(None, load_wav, path)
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
    """把树莓派麦克风 PCM 推给浏览器；?analyze=1 时同时推送实时识别事件。"""

    def check_origin(self, origin):
        return True

    def open(self):
        self._closed = False
        self._loop = tornado.ioloop.IOLoop.current()
        analyze = self.get_query_argument("analyze", "0") in ("1", "true", "yes")
        self.analyzer = LiveAnalyzer(sr=SAMPLE_RATE) if analyze else None
        self._send_json(
            {"kind": "hello", "sample_rate": SAMPLE_RATE, "channels": 1, "analyze": self.analyzer is not None}
        )
        mic_hub.add_client(self)

    # 以下两个方法由采集线程调用，通过 IOLoop 回到主线程发送
    def on_chunk(self, data: bytes):
        if not self._closed:
            self._loop.add_callback(self._handle_chunk, data)

    def on_error(self, message: str):
        if not self._closed:
            self._loop.add_callback(self._handle_error, message)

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
            if self.analyzer is not None:
                event = self.analyzer.push_pcm16(data)
                if event:
                    self._send_json(event)
        except tornado.websocket.WebSocketClosedError:
            self._closed = True

    def _handle_error(self, message: str):
        if not self._closed:
            self._send_json({"kind": "error", "message": message})

    def on_message(self, message):
        if message == "reset" and self.analyzer is not None:
            self.analyzer.reset()

    def on_close(self):
        self._closed = True
        mic_hub.remove_client(self)
        self.analyzer = None


class IndexHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "x-requested-with")
        self.set_header("Content-Type", "text/html; charset=UTF-8")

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
            (r"/ws/mic", MicWebSocket),
            (r"/js/(.*)", tornado.web.StaticFileHandler, {"path": os.path.join(frontend_dir, "js")}),
            (r"/css/(.*)", tornado.web.StaticFileHandler, {"path": os.path.join(frontend_dir, "css")}),
            (r"/resources/(.*)", tornado.web.StaticFileHandler, {"path": resources_dir}),
        ],
        **settings,
    )


async def init_app():
    app = make_app()
    app.listen(8888)
    print("Server running on http://0.0.0.0:8888")


if __name__ == "__main__":
    tornado.ioloop.IOLoop.current().run_sync(init_app)
    tornado.ioloop.IOLoop.current().start()
