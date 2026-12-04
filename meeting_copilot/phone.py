"""Chế độ điện thoại: điện thoại (trình duyệt) thu âm, gửi về laptop qua Tailscale; laptop xử lý như bình thường.

Laptop chạy một máy chủ nhỏ CHỈ nghe ở 127.0.0.1 (không mở cổng ra mạng). `tailscale serve` đưa nó lên
địa chỉ HTTPS riêng trong mạng Tailscale của bạn — trình duyệt điện thoại bắt buộc HTTPS mới cho dùng mic.
Mọi yêu cầu phải kèm mã truy cập (`?t=...`).

Giao thức (WebSocket /ws):
  điện thoại → laptop, khung nhị phân: [seq u32 LE][gap_ms u32 LE][PCM s16le 16 kHz mono, 100 ms]
     seq tăng 1 mỗi 100 ms; gap_ms > 0 nghĩa là ngay trước khung này mic đã dừng gap_ms mili-giây
     (vd tắt màn hình). Khung gửi lại trùng seq bị bỏ qua, nên điện thoại có thể gửi lại thoải mái.
  điện thoại → laptop, JSON: {"type":"hello","sid":...}  {"type":"stop"}  {"type":"ping"}
  laptop → điện thoại, JSON: welcome / ack / alert / note / line / status / ended
"""
from __future__ import annotations

import asyncio
import hmac
import json
import secrets
import shutil
import struct
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from .audio import BYTES_PER_SEC, AudioError, Feed
from .transcript import fmt_time

DEFAULT_PORT = 8770                  # tránh 8765 hay bị dự án khác dùng
TAILSCALE_HTTPS_PORT = 8443          # cổng riêng, không đụng cấu hình `tailscale serve` của dự án khác
FRAME_MS = 100
FRAME_BYTES = BYTES_PER_SEC * FRAME_MS // 1000
HEADER = struct.Struct("<II")
MAX_GAP_SEC = 30 * 60                # chèn im lặng tối đa 30 phút cho một lần mất âm thanh
SILENCE_WARN_SEC = 15                # không nhận âm thanh quá lâu → báo Telegram
ACK_EVERY = 10                       # khung
TOKEN_FILE = ".phone_token"


@dataclass
class Gap:
    start_sec: float
    seconds: float
    reason: str

    @property
    def label(self) -> str:
        return (f"Mất âm thanh {fmt_time(self.start_sec)}–{fmt_time(self.start_sec + self.seconds)} "
                f"({self.seconds:.0f} giây, {self.reason})")


def load_or_create_token(env_token: str = "", path: str | Path = TOKEN_FILE) -> str:
    """Mã truy cập cố định (để lưu dấu trang trên điện thoại): PHONE_TOKEN trong .env, hoặc file .phone_token."""
    if env_token.strip():
        return env_token.strip()
    p = Path(path)
    if p.is_file():
        token = p.read_text(encoding="utf-8").strip()
        if len(token) >= 16:
            return token
    token = secrets.token_urlsafe(18)
    p.write_text(token + "\n", encoding="utf-8")
    return token


def tailscale_dns_name() -> str | None:
    """Tên máy trong mạng Tailscale (vd laptop.tail1234.ts.net), nếu lệnh tailscale có trên máy."""
    exe = shutil.which("tailscale")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5)
        name = json.loads(out.stdout or "{}").get("Self", {}).get("DNSName", "")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return name.rstrip(".") or None


def funnel_exposes_port(port: int, status_json: str) -> bool:
    """True nếu cấu hình `tailscale serve status --json` có một Funnel (công khai internet) trỏ vào cổng nội bộ này."""
    try:
        cfg = json.loads(status_json or "{}")
    except ValueError:
        return False
    allow = {k for k, v in (cfg.get("AllowFunnel") or {}).items() if v}
    targets = (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}")
    for host_port, web in (cfg.get("Web") or {}).items():
        if host_port not in allow:
            continue
        for handler in ((web or {}).get("Handlers") or {}).values():
            proxy = str((handler or {}).get("Proxy") or "")
            if any(t in proxy for t in targets) or proxy.rstrip("/").endswith(f":{port}") or proxy == str(port):
                return True
    return False


def check_not_public(port: int) -> str | None:
    """Trả về cảnh báo nếu cổng nội bộ đang bị Funnel đưa ra internet; None nếu ổn hoặc không kiểm tra được."""
    exe = shutil.which("tailscale")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "serve", "status", "--json"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if funnel_exposes_port(port, out.stdout):
        return (f"Cổng nội bộ {port} đang được Tailscale Funnel đưa CÔNG KHAI ra internet (xem `tailscale serve status`). "
                f"Chọn cổng khác bằng --port, vd --port {port + 1}, và trỏ `tailscale serve --https=8443` vào cổng đó.")
    return None


def page_html() -> str:
    return resources.files("meeting_copilot").joinpath("web/phone.html").read_text(encoding="utf-8")


class PhoneServer:
    """Nguồn âm thanh từ điện thoại. Dùng như MicSource: `run(feed, stop)` chặn tới khi kết thúc họp."""

    def __init__(self, token: str, host: str = "127.0.0.1", port: int = DEFAULT_PORT, log=print,
                 silence_warn_sec: float = SILENCE_WARN_SEC):
        if len(token) < 16:
            raise ValueError("Mã truy cập quá ngắn.")
        self.token = token
        self.host = host
        self.port = port
        self._log = log
        self.silence_warn_sec = silence_warn_sec
        self.on_warning: Callable[[str], None] = lambda text: None   # session gán: gửi Telegram
        self.on_gap: Callable[[Gap], None] = lambda gap: None        # session gán: ghi chú vào transcript
        self.gaps: list[Gap] = []
        self._html = page_html()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._server = None
        self._started = threading.Event()
        self._start_error: BaseException | None = None
        self._audio_ready: asyncio.Event | None = None
        self._feed: Feed | None = None
        self._stop: threading.Event | None = None
        self._client = None
        self._sid: str | None = None
        self._expected = 0
        self._fed_bytes = 0
        self._frames_since_ack = 0
        self._last_frame = 0.0
        self._warned = False
        self._ended = False
        self._history: deque[dict] = deque(maxlen=40)

    # ------------------------------------------------------------ vòng đời
    def start(self) -> None:
        self._thread = threading.Thread(target=self._thread_main, name="phone-server", daemon=True)
        self._thread.start()
        self._started.wait(10)
        if self._start_error:
            raise AudioError(f"Không mở được cổng {self.port} cho chế độ điện thoại: {self._start_error}. "
                             f"Đổi cổng bằng --port.") from self._start_error

    def _thread_main(self) -> None:
        asyncio.run(self._serve())

    async def _serve(self) -> None:
        from websockets.asyncio.server import serve

        self._loop = asyncio.get_running_loop()
        self._audio_ready = asyncio.Event()
        self._closing = asyncio.Event()
        try:
            self._server = await serve(self._handler, self.host, self.port, process_request=self._process_request,
                                       max_size=2 ** 20, compression=None)
        except OSError as e:
            self._start_error = e
            self._started.set()
            return
        self.port = self._server.sockets[0].getsockname()[1]   # port=0 → cổng hệ thống chọn (dùng khi test)
        self._started.set()
        await self._closing.wait()
        self._server.close()
        await self._server.wait_closed()

    def run(self, feed: Feed, stop: threading.Event) -> None:
        """Bắt đầu nhận âm thanh; chặn tới khi `stop` được đặt (gõ q, Ctrl+C, hoặc bấm Kết thúc trên điện thoại)."""
        self._feed, self._stop = feed, stop
        self._loop.call_soon_threadsafe(self._audio_ready.set)
        while not stop.wait(0.5):
            self._watchdog()

    def close(self, final_text: str | None = None) -> None:
        self._ended = True
        if final_text:
            self.broadcast("ended", final_text)
        if self._loop and not self._loop.is_closed():
            time.sleep(0.3)  # cho tin cuối kịp tới điện thoại
            self._loop.call_soon_threadsafe(self._closing.set)
        if self._thread:
            self._thread.join(5)

    @property
    def audio_seconds(self) -> float:
        return self._fed_bytes / BYTES_PER_SEC

    # ------------------------------------------------------------ gửi lên điện thoại
    def broadcast(self, kind: str, text: str, **extra) -> None:
        msg = {"type": kind, "text": text, "at": time.strftime("%H:%M:%S"), **extra}
        if kind in ("alert", "note", "status", "ended"):
            self._history.append(msg)
        if self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._send_json(msg), self._loop)

    async def _send_json(self, msg: dict) -> None:
        ws = self._client
        if ws is None:
            return
        try:
            await ws.send(json.dumps(msg, ensure_ascii=False))
        except Exception:
            pass

    # ------------------------------------------------------------ HTTP
    def _token_ok(self, query: str) -> bool:
        token = parse_qs(query).get("t", [""])[0]
        return hmac.compare_digest(token.encode(), self.token.encode())

    def _process_request(self, connection, request):
        url = urlsplit(request.path)
        ok = self._token_ok(url.query)
        if url.path == "/ws":
            return None if ok else connection.respond(403, "Sai mã truy cập\n")
        if url.path in ("/", "/index.html"):
            if not ok:
                return self._html_response(connection, 403, "<h2>Sai mã truy cập.</h2><p>Mở đúng địa chỉ laptop in ra.</p>")
            return self._html_response(connection, 200, self._html)
        return connection.respond(404, "Không có\n")

    @staticmethod
    def _html_response(connection, status: int, body: str):
        resp = connection.respond(status, body)
        del resp.headers["Content-Type"]
        resp.headers["Content-Type"] = "text/html; charset=utf-8"
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Referrer-Policy"] = "no-referrer"   # mã truy cập nằm trong địa chỉ
        return resp

    # ------------------------------------------------------------ WebSocket
    async def _handler(self, ws) -> None:
        old = self._client
        self._client = ws
        if old is not None:
            try:
                await old.close(4000, "Đã có kết nối mới từ điện thoại")
            except Exception:
                pass
        try:
            hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
            sid = str(hello.get("sid") or "")[:64]
            if hello.get("type") != "hello" or not sid:
                return
            if sid != self._sid:
                if self._sid is not None and self._fed_bytes:
                    self._log("(Điện thoại mở lại trang — tiếp tục cùng cuộc họp.)")
                self._sid, self._expected = sid, 0
            await self._audio_ready.wait()
            self._frames_since_ack = 0
            await ws.send(json.dumps({"type": "welcome", "expect": self._expected, "ended": self._ended,
                                      "audio_sec": round(self.audio_seconds)}))
            for msg in list(self._history):
                await ws.send(json.dumps(msg, ensure_ascii=False))
            async for msg in ws:
                if isinstance(msg, bytes):
                    self._on_frame(msg)
                    self._frames_since_ack += 1
                    if self._frames_since_ack >= ACK_EVERY:
                        self._frames_since_ack = 0
                        await ws.send(json.dumps({"type": "ack", "upto": self._expected}))
                    continue
                data = json.loads(msg)
                kind = data.get("type")
                if kind == "stop":
                    await ws.send(json.dumps({"type": "ack", "upto": self._expected}))
                    if self._stop and not self._stop.is_set():
                        self._log("\n📱 Điện thoại bấm Kết thúc.")
                        self._stop.set()
                elif kind == "ping":
                    await ws.send(json.dumps({"type": "ack", "upto": self._expected}))
        except Exception:
            pass  # rớt mạng, JSON sai... điện thoại sẽ tự nối lại
        finally:
            if self._client is ws:
                self._client = None

    def _on_frame(self, msg: bytes) -> None:
        if self._feed is None or len(msg) <= HEADER.size or self._ended:
            return
        seq, gap_ms = HEADER.unpack_from(msg)
        pcm = msg[HEADER.size:]
        if len(pcm) % 2:
            pcm = pcm[:-1]
        if seq < self._expected:
            return  # khung gửi lại, đã nhận rồi
        if seq > self._expected:
            # Điện thoại đã bỏ bớt khung cũ (bộ đệm đầy khi mất mạng quá lâu).
            self._insert_gap((seq - self._expected) * FRAME_MS / 1000, "điện thoại mất mạng quá lâu, bộ đệm đầy")
            self._expected = seq
        if gap_ms:
            self._insert_gap(gap_ms / 1000, "điện thoại tắt màn hình hoặc mic tạm dừng")
        self._feed(pcm)
        self._fed_bytes += len(pcm)
        self._expected = seq + 1
        self._last_frame = time.monotonic()
        if self._warned:
            self._warned = False
            self._later(self.on_warning, "✅ Đã nhận lại âm thanh từ điện thoại.")

    def _insert_gap(self, seconds: float, reason: str) -> None:
        if seconds < 1.0:
            return
        gap = Gap(self.audio_seconds, min(seconds, MAX_GAP_SEC), reason)
        # Chèn im lặng để mốc thời gian trong transcript khớp giờ thật; đoạn im lặng không tốn lượt chép lời.
        remaining = int(gap.seconds * BYTES_PER_SEC) // 2 * 2
        block = b"\x00" * (BYTES_PER_SEC * 10)
        while remaining > 0:
            n = min(remaining, len(block))
            self._feed(block[:n])
            self._fed_bytes += n
            remaining -= n
        self.gaps.append(gap)
        self._log(f"\n⚠️  {gap.label}")
        self._later(self.on_gap, gap)

    def _watchdog(self) -> None:
        if self._ended or not self._last_frame or self._warned:
            return
        silent = time.monotonic() - self._last_frame
        if silent >= self.silence_warn_sec:
            self._warned = True
            where = "kết nối vẫn mở — có thể đã tắt màn hình" if self._client else "mất kết nối mạng"
            self._later(self.on_warning, f"⚠️ Không nhận được âm thanh từ điện thoại {silent:.0f} giây ({where}). "
                                         f"Mở lại màn hình / kiểm tra mạng. Copilot vẫn đang chạy.")

    @staticmethod
    def _later(fn, arg) -> None:
        # Gửi Telegram / ghi transcript ở luồng riêng: không được chặn việc nhận âm thanh.
        threading.Thread(target=fn, args=(arg,), daemon=True).start()


def phone_url(token: str, dns_name: str | None, https_port: int = TAILSCALE_HTTPS_PORT) -> str:
    host = dns_name or "<tên-laptop>.<tên-mạng>.ts.net"
    return f"https://{host}:{https_port}/?t={token}"


def tailscale_serve_command(port: int = DEFAULT_PORT, https_port: int = TAILSCALE_HTTPS_PORT) -> str:
    return f"tailscale serve --bg --https={https_port} http://127.0.0.1:{port}"
