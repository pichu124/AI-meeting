"""Chép lời bằng Soniox (TÙY CHỌN, TRẢ PHÍ): luồng liên tục qua WebSocket, có tách người nói. CHỈ chép lời.

Tài liệu: https://soniox.com/docs/stt/api-reference/websocket-api
- Khóa gửi qua header Authorization (trường `api_key` trong config bị bỏ từ 15/01/2027).
- Kết thúc luồng bằng một khung TEXT rỗng "" rồi chờ phản hồi `finished`.
"""
from __future__ import annotations

import asyncio
import json
import queue
import threading
import time
from typing import Callable

from ..audio import BLOCK_BYTES, BYTES_PER_SEC
from .base import AudioChunk, FatalError, OnSegment, Segment, Transcriber

SONIOX_URL = "wss://stt-rt.soniox.com/transcribe-websocket"
_SKIP_TOKENS = ("<end>", "<fin>")
_AUTH_CODES = (401, 402, 403)
# Soniox tính tiền theo thời gian luồng MỞ (kể cả lúc không gửi âm thanh) và đóng luồng nếu 20 giây không nhận
# được gì. Vì vậy: chỉ mở luồng khi có âm thanh; ping mỗi 5 giây; im quá 45 giây thì đóng, có âm thanh lại thì mở lại.
IDLE_CLOSE_SEC = 45.0
PING_SEC = 5.0


def _explain(code: int) -> str:
    if code == 402:
        return "tài khoản API hết tiền hoặc chưa nạp tiền — nạp tại console.soniox.com → Billing"
    if code in (401, 403):
        return "khóa API sai hoặc đã bị xóa — kiểm tra SONIOX_API_KEY (khóa API ở console.soniox.com, không phải App)"
    return "yêu cầu không hợp lệ"


class SonioxTranscriber(Transcriber):
    name = "soniox"
    streaming = True

    def __init__(self, api_key: str, model: str = "stt-rt-v6", terms: list[str] | None = None,
                 url: str = SONIOX_URL, max_speed: float | None = None, max_backoff: float = 30.0,
                 log: Callable[[str], None] = print, idle_close_sec: float = IDLE_CLOSE_SEC,
                 ping_sec: float = PING_SEC, **_ignored):
        if not api_key:
            raise FatalError("Thiếu SONIOX_API_KEY trong .env (console.soniox.com). Soniox là dịch vụ trả phí.")
        self.api_key = api_key
        self.model = model
        self.terms = list(terms or [])
        self.url = url
        self.max_speed = max_speed  # None = gửi ngay khi có (mic đã là thời gian thực)
        self.max_backoff = max_backoff
        self._log = log
        self._q: queue.Queue[bytes | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._on_segment: OnSegment | None = None
        self._abort = threading.Event()
        self._fatal: str | None = None
        self._ended = False
        self._offset_sec = 0.0  # âm thanh đã gửi ở các kết nối trước (sau khi nối lại)
        self._sent_bytes = 0
        self.idle_close_sec = idle_close_sec
        self.ping_sec = ping_sec
        self._pending: bytes | None = None   # khối âm thanh đầu tiên chờ mở kết nối
        self.sessions = 0

    def build_config(self) -> dict:
        return {
            "model": self.model,
            "audio_format": "pcm_s16le",
            "sample_rate": 16000,
            "num_channels": 1,
            "language_hints": ["vi", "en"],
            "enable_speaker_diarization": True,
            "context": {
                "general": [{"key": "domain",
                             "value": "Investment banking, M&A, định giá, thị trường vốn Việt Nam"}],
                "terms": self.terms,
            },
        }

    # ---- interface ----
    def start(self, on_segment: OnSegment) -> None:
        self._on_segment = on_segment
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()), name="stt-soniox", daemon=True)
        self._thread.start()

    def feed(self, pcm: bytes) -> None:
        for i in range(0, len(pcm), BLOCK_BYTES):
            self._q.put(pcm[i: i + BLOCK_BYTES])

    def finish(self, timeout: float | None = None) -> list[AudioChunk]:
        self._q.put(None)
        if self._thread:
            self._thread.join(timeout)
            if self._thread.is_alive():
                self._abort.set()
                self._thread.join(10)
        return []

    @property
    def error(self) -> str | None:
        return self._fatal

    # ---- nội bộ ----
    async def _main(self) -> None:
        backoff = 2.0
        while not self._abort.is_set() and not self._ended:
            if self._pending is None:
                block = await self._wait_for_audio()     # chưa có âm thanh thì chưa mở luồng (không tốn tiền)
                if block is None:
                    self._ended = True
                    return
                self._pending = block
            try:
                await self._session()
                backoff = 2.0
            except FatalError as e:
                self._fatal = str(e)
                self._log(f"❌ soniox: {e}")
                return
            except Exception as e:  # mất mạng, máy chủ đóng kết nối... → nối lại
                if self._ended or self._abort.is_set():
                    return
                self._log(f"(soniox: mất kết nối [{type(e).__name__}] — nối lại sau {backoff:.0f}s; "
                          f"âm thanh trong lúc chờ vẫn được giữ)")
                await self._sleep(backoff)
                backoff = min(backoff * 2, self.max_backoff)

    async def _wait_for_audio(self) -> bytes | None:
        while not self._abort.is_set():
            try:
                return self._q.get_nowait()
            except queue.Empty:
                await asyncio.sleep(0.05)
        return None

    async def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end and not self._abort.is_set():
            await asyncio.sleep(0.1)

    async def _session(self) -> None:
        import websockets  # import muộn: không dùng Soniox thì không cần

        headers = {"Authorization": f"Bearer {self.api_key}"}
        try:
            ws_cm = websockets.connect(self.url, additional_headers=headers, max_size=None)
            ws = await ws_cm.__aenter__()
        except Exception as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status in _AUTH_CODES:
                raise FatalError(f"Soniox từ chối (HTTP {status}): {_explain(status)}.") from e
            raise
        self._offset_sec = self._sent_bytes / BYTES_PER_SEC
        self.sessions += 1
        try:
            await ws.send(json.dumps(self.build_config()))
            sender = asyncio.create_task(self._sender(ws))
            receiver = asyncio.create_task(self._receiver(ws))
            try:
                await asyncio.wait({sender, receiver}, return_when=asyncio.FIRST_EXCEPTION)
            finally:
                for task in (sender, receiver):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(sender, receiver, return_exceptions=True)
            for task in (receiver, sender):
                if not task.cancelled() and task.exception():
                    raise task.exception()
        finally:
            await ws_cm.__aexit__(None, None, None)

    async def _sender(self, ws) -> None:
        t0 = last_audio = last_ping = time.monotonic()
        sent = 0
        while True:
            if self._abort.is_set():
                self._ended = True
                await ws.send("")
                return
            now = time.monotonic()
            if now - last_ping >= self.ping_sec:
                await ws.send(json.dumps({"type": "ping"}))   # giữ luồng mở + phát hiện rớt mạng
                last_ping = now
            if self._pending is not None:
                block, self._pending = self._pending, None
            else:
                try:
                    block = self._q.get_nowait()
                except queue.Empty:
                    if now - last_audio >= self.idle_close_sec:
                        await ws.send("")  # im lâu (vd tắt màn hình): đóng luồng cho đỡ tốn tiền, có âm thanh sẽ mở lại
                        return
                    await asyncio.sleep(0.02)
                    continue
            if block is None:
                self._ended = True
                await ws.send("")  # khung text rỗng = kết thúc luồng
                return
            await ws.send(block)
            last_audio = time.monotonic()
            sent += len(block)
            self._sent_bytes += len(block)
            if self.max_speed:  # khi đọc từ file: không gửi nhanh hơn max_speed × thời gian thực
                ahead = sent / BYTES_PER_SEC / self.max_speed - (time.monotonic() - t0)
                if ahead > 0:
                    await asyncio.sleep(ahead)

    async def _receiver(self, ws) -> None:
        async for msg in ws:
            if isinstance(msg, bytes):
                continue
            res = json.loads(msg)
            code = res.get("error_code")
            if code:
                text = f"Soniox lỗi {code}: {res.get('error_message')}"
                if code in _AUTH_CODES or code == 400:
                    raise FatalError(f"{text} — {_explain(code)}")
                raise RuntimeError(text)
            self._emit(res.get("tokens") or [])
            if res.get("finished"):
                return

    def _emit(self, tokens: list[dict]) -> None:
        """Gom các token đã chốt (is_final) liền nhau cùng người nói thành một Segment."""
        run_text, run_spk, run_start = "", None, None
        for tok in tokens:
            if not tok.get("is_final"):
                continue
            text = tok.get("text", "")
            if not text or text in _SKIP_TOKENS:
                continue
            spk = str(tok.get("speaker", "?"))
            if run_text and spk != run_spk:
                self._send_segment(run_text, run_spk, run_start)
                run_text, run_start = "", None
            if not run_text:
                run_spk = spk
                ms = tok.get("start_ms")
                run_start = self._offset_sec + ms / 1000 if isinstance(ms, (int, float)) else None
            run_text += text
        if run_text:
            self._send_segment(run_text, run_spk, run_start)

    def _send_segment(self, text: str, speaker: str | None, start: float | None) -> None:
        if self._on_segment:
            self._on_segment(Segment(text=text, start_sec=start, speaker=speaker))
