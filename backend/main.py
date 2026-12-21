import os
import platform
import tornado.ioloop
import tornado.web
import aiofiles
import tornado.websocket
import pyaudio
import numpy as np
from tornado.web import RequestHandler

# SOUND_DIR = "F:/BudgieSounds/slice"
SOUND_DIR = "../resources/sounds"

# 修改全局音频参数
CHUNK = 1024  # 进一步减小缓冲区大小以降低延迟
FORMAT = pyaudio.paInt16
CHANNELS = 1  # 改为单声道
RATE = 48000  # 确保采样率匹配
SILENCE_THRESHOLD = 500  # 降低静音阈值，提高灵敏度

def get_audio_device_index():
    system = platform.system()
    p = pyaudio.PyAudio()
    
    if system == "Windows":
        # 在Windows上查找默认设备
        default_input = p.get_default_input_device_info()
        default_output = p.get_default_output_device_info()
        print(f"Using default devices - Input: {default_input['name']}, Output: {default_output['name']}")
        print(default_input['index'], default_output['index'])
        return default_input['index'], default_output['index']
    else:
        # 在树莓派上使用WM8960
        for i in range(p.get_device_count()):
            dev_info = p.get_device_info_by_index(i)
            print(f"Device {i}: {dev_info['name']}, Input: {dev_info['maxInputChannels']}, Output: {dev_info['maxOutputChannels']}")
            if "WM8960" in dev_info['name']:
                print(f"Using WM8960 device - Input: {i}, Output: {i}")
                return i, i
        raise Exception("WM8960 device not found")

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
            sound_path = os.path.join(SOUND_DIR, f"Budgie Sounds {sound_id}.wav")
            if not os.path.exists(sound_path):
                self.set_status(404)
                return self.finish({"error": "Sound file not found"})

            self.set_header("Content-Type", "audio/wav")
            async with aiofiles.open(sound_path, mode='rb') as f:
                content = await f.read()
                self.write(content)
        except Exception as e:
            self.set_status(500)
            self.finish({"error": str(e)})

class AudioWebSocket(tornado.websocket.WebSocketHandler):
    clients = set()
    audio = pyaudio.PyAudio()
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "x-requested-with")
        self.set_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def check_origin(self, origin):
        return True

    def open(self):
        try:
            AudioWebSocket.clients.add(self)
            _, output_device_index = get_audio_device_index()
            
            self.stream = self.audio.open(
                format=FORMAT,
                channels=CHANNELS,
                rate=RATE,
                output=True,
                output_device_index=output_device_index,
                frames_per_buffer=CHUNK,
                stream_callback=None,
                start=True  # 立即启动流
            )
            
            print("WebSocket opened and audio stream started")
        except Exception as e:
            print(f"Error opening audio stream: {e}")
            self.close()

    def on_message(self, message):
        if isinstance(message, bytes):
            try:
                data = np.frombuffer(message, dtype=np.int16)
                
                # 应用更温和的平滑处理
                window_size = 2  # 减小窗口大小，减少延迟
                data = np.convolve(data, np.ones(window_size)/window_size, mode='valid')
                data = data.astype(np.int16)  # 转换回int16格式
                
                rms = np.sqrt(np.mean(np.square(data.astype(np.float32))))
                
                if rms >= SILENCE_THRESHOLD:
                    self.stream.write(data.tobytes(), exception_on_underflow=False)
                    
            except Exception as e:
                print(f"Error processing audio: {e}")

    def on_close(self):
        try:
            AudioWebSocket.clients.remove(self)
            if hasattr(self, 'stream'):
                self.stream.stop_stream()
                self.stream.close()
            print("WebSocket closed and audio stream stopped")
        except Exception as e:
            print(f"Error closing audio stream: {e}")

class IndexHandler(RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "x-requested-with")
        self.set_header("Content-Type", "text/html; charset=UTF-8")

    async def get(self):
        try:
            frontend_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")
            index_path = os.path.join(frontend_dir, "index.html")
            async with aiofiles.open(index_path, mode='r', encoding='utf-8') as f:
                content = await f.read()
                self.write(content)
        except Exception as e:
            self.set_status(500)
            self.finish({"error": str(e)})

async def init_app():
    base_dir = os.path.dirname(os.path.dirname(__file__))
    frontend_dir = os.path.join(base_dir, "frontend")
    resources_dir = os.path.join(base_dir, "resources")
    
    settings = {
        "static_path": frontend_dir,
        "debug": True
    }
    
    app = tornado.web.Application([
        (r"/", IndexHandler),
        (r"/sound/(.+)", SoundHandler),
        (r"/ws", AudioWebSocket),
        (r"/js/(.*)", tornado.web.StaticFileHandler, {"path": os.path.join(frontend_dir, "js")}),
        (r"/css/(.*)", tornado.web.StaticFileHandler, {"path": os.path.join(frontend_dir, "css")}),
        (r"/resources/(.*)", tornado.web.StaticFileHandler, {"path": resources_dir}),
    ], **settings)
    
    app.listen(8888)
    print("Server running on http://0.0.0.0:8888")

if __name__ == "__main__":
    tornado.ioloop.IOLoop.current().run_sync(init_app)
    tornado.ioloop.IOLoop.current().start()
