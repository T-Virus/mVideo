"""假 CosyVoice WebUI：模拟 Gradio 5 的 /config 与 /gradio_api/call 接口。

用于在没有真实 CosyVoice 服务时验证 TTS 客户端的 HTTP 调用路径。
启动：python tests/mock_cosyvoice.py   （监听 18081）
"""
from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

# 一段 1 秒静音 wav（44.1k 单声道）
WAV = Path(tempfile.gettempdir()) / "mock_tts.wav"


def make_wav() -> None:
    try:
        from ..config import ffmpeg_exe
    except ImportError:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from offline_client.config import ffmpeg_exe
    subprocess.run(
        [ffmpeg_exe(), "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
         "-t", "1", "-c:a", "pcm_s16le", str(WAV)],
        capture_output=True, timeout=30,
    )


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def _send(self, data: object, ctype: str = "application/json") -> None:
        if isinstance(data, bytes):
            body = data
        elif isinstance(data, str):
            body = data.encode("utf-8")
        else:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/config":
            self._send({"version": "5.0.0", "dependencies": [{"api_name": "generate_audio"}]})
        elif "/gradio_api/call/generate_audio/" in path:
            b64 = base64.b64encode(WAV.read_bytes()).decode()
            self._send(
                f'event: complete\ndata: {{"data": [{{"path": null, "data": "data:audio/wav;base64,{b64}"}}]}}\n\n',
                "text/event-stream",
            )
        else:
            self._send({"ok": True})

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = {}
        assert isinstance(payload.get("data"), list) and len(payload["data"]) == 10
        self._send({"event_id": "mock-event-1"})


if __name__ == "__main__":
    make_wav()
    print("假 CosyVoice Gradio 服务：http://127.0.0.1:18081", flush=True)
    ThreadingHTTPServer(("127.0.0.1", 18081), Handler).serve_forever()
