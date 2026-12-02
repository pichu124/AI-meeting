"""Interface chung cho khâu CHÉP LỜI.

Mọi dịch vụ chép lời (Groq, Gemini, Soniox...) cài đặt `Transcriber`:
    start(on_segment) → feed(pcm) nhiều lần → finish()
Phần còn lại của chương trình chỉ biết interface này, nên thêm/đổi dịch vụ
không phải sửa chỗ khác. Khâu này CHỈ chép lời — không phân tích.
"""
from __future__ import annotations

import queue
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable

from ..audio import BYTES_PER_SEC, pcm_to_wav, peak_rms
from ..transcript import fmt_time


@dataclass
class Segment:
    """Một mẩu lời chép. `speaker` chỉ có ở dịch vụ dạng luồng (Soniox)."""
    text: str
    start_sec: float | None = None
    speaker: str | None = None
    chunk_index: int | None = None


@dataclass
class AudioChunk:
    index: int
    start_sec: float  # tính cả phần chồng lấn ở đầu
    end_sec: float
    pcm: bytes

    def wav(self) -> bytes:
        return pcm_to_wav(self.pcm)

    @property
    def label(self) -> str:
        return f"#{self.index} [{fmt_time(self.start_sec)}–{fmt_time(self.end_sec)}]"


@dataclass
class ChunkStat:
    index: int
    start_sec: float
    end_sec: float
    text: str = ""
    seconds: float = 0.0
    attempts: int = 0
    status: str = "ok"  # ok | silent | failed


class STTError(Exception):
    """Lỗi chép lời."""


class RateLimitError(STTError):
    """HTTP 429 — chờ rồi thử lại."""

    def __init__(self, message: str = "429", retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class TransientError(STTError):
    """Mất mạng / lỗi máy chủ tạm thời — giữ đoạn âm thanh và thử lại."""


class FatalError(STTError):
    """Sai khóa, sai cấu hình... thử lại cũng vô ích."""


OnSegment = Callable[[Segment], None]

# 429 mà phải chờ lâu hơn mức này thì coi như hết hạn mức (không chờ trong lúc họp).
MAX_RATE_LIMIT_WAIT_SEC = 300.0


def _fmt_wait(seconds: float) -> str:
    seconds = int(seconds)
    if seconds >= 3600:
        return f"{seconds // 3600} giờ {seconds % 3600 // 60} phút"
    return f"{max(1, seconds // 60)} phút"


class Transcriber(ABC):
    name: str = "?"
    model: str = ""
    streaming: bool = False

    @property
    def label(self) -> str:
        return f"{self.name}:{self.model}" if self.model else self.name

    @abstractmethod
    def start(self, on_segment: OnSegment) -> None:
        """Bắt đầu phiên; mỗi mẩu lời chép xong sẽ gọi `on_segment`."""

    @abstractmethod
    def feed(self, pcm: bytes) -> None:
        """Đưa thêm âm thanh PCM s16le 16 kHz mono. Không được chặn lâu."""

    @abstractmethod
    def finish(self, timeout: float | None = None) -> list[AudioChunk]:
        """Kết thúc: chép nốt phần còn lại (tối đa `timeout` giây).

        Trả về các đoạn âm thanh CHƯA chép được (vd do mất mạng) để lưu lại.
        """

    @property
    def error(self) -> str | None:
        return None


class ChunkedTranscriber(Transcriber):
    """Nền chung cho dịch vụ chép lời theo từng đoạn (Groq, Gemini).

    - Cắt âm thanh thành đoạn `chunk_sec` giây, chồng lấn `overlap_sec` giây với đoạn trước.
    - Chép lần lượt theo đúng thứ tự trong một luồng riêng.
    - 429 → backoff (theo `retry-after` nếu có); mất mạng → GIỮ đoạn đó và thử lại mãi
      cho tới khi kết thúc phiên, nên không sập và không mất chữ khi mạng chập chờn.
    Lớp con chỉ cần cài `transcribe_chunk`.
    """

    def __init__(self, chunk_sec: float = 30, overlap_sec: float = 1.5, silence_rms: float = 50,
                 max_backoff: float = 30.0, wait: Callable[[float], object] | None = None,
                 log: Callable[[str], None] = print):
        self.chunk_bytes = int(chunk_sec * BYTES_PER_SEC) // 2 * 2
        self.overlap_bytes = int(overlap_sec * BYTES_PER_SEC) // 2 * 2
        self.silence_rms = silence_rms
        self.max_backoff = max_backoff
        self._log = log
        self._abort = threading.Event()
        self._wait = wait or self._abort.wait
        self._buf = bytearray()
        self._tail = b""
        self._pos_bytes = 0  # số byte đã cắt thành đoạn
        self._next_index = 0
        self._lock = threading.Lock()
        self._queue: queue.Queue[AudioChunk | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._on_segment: OnSegment | None = None
        self._last_text = ""
        self._fatal: str | None = None
        self._unfinished: list[AudioChunk] = []
        self._silent_streak = 0
        self.last_error: str | None = None  # lỗi tạm thời gần nhất (429 / mất mạng / quá tải)
        # Chế độ điện thoại tự chèn im lặng khi mất âm thanh và có cảnh báo riêng → tắt cảnh báo "mic im lặng".
        self.warn_on_silence = True
        self.stats: list[ChunkStat] = []

    # ---- lớp con cài đặt ----
    @abstractmethod
    def transcribe_chunk(self, chunk: AudioChunk, prev_text: str) -> str:
        """Chép một đoạn. Ném RateLimitError / TransientError / FatalError khi lỗi."""

    # ---- interface ----
    def start(self, on_segment: OnSegment) -> None:
        self._on_segment = on_segment
        self._worker = threading.Thread(target=self._run, name=f"stt-{self.name}", daemon=True)
        self._worker.start()

    def feed(self, pcm: bytes) -> None:
        with self._lock:
            self._buf.extend(pcm)
            while len(self._buf) >= self.chunk_bytes:
                self._cut(self.chunk_bytes)

    def finish(self, timeout: float | None = None) -> list[AudioChunk]:
        with self._lock:
            if len(self._buf) >= BYTES_PER_SEC // 2:  # còn ít nhất 0,5 giây
                self._cut(len(self._buf) // 2 * 2)
            self._buf.clear()
        self._queue.put(None)
        if self._worker:
            self._worker.join(timeout)
            if self._worker.is_alive():
                self._abort.set()  # hết giờ chờ: thôi thử lại, giữ các đoạn còn dở
                self._worker.join(10)
        return list(self._unfinished)

    @property
    def error(self) -> str | None:
        return self._fatal

    @property
    def pending(self) -> int:
        return self._queue.qsize()

    # ---- nội bộ ----
    def _cut(self, nbytes: int) -> None:
        new = bytes(self._buf[:nbytes])
        del self._buf[:nbytes]
        start = (self._pos_bytes - len(self._tail)) / BYTES_PER_SEC
        end = (self._pos_bytes + nbytes) / BYTES_PER_SEC
        chunk = AudioChunk(self._next_index, start, end, self._tail + new)
        self._next_index += 1
        self._pos_bytes += nbytes
        self._tail = new[-self.overlap_bytes:] if self.overlap_bytes else b""
        self._queue.put(chunk)

    def _run(self) -> None:
        while True:
            chunk = self._queue.get()
            if chunk is None:
                return
            if self._abort.is_set() or self._fatal:
                self._unfinished.append(chunk)
                self.stats.append(ChunkStat(chunk.index, chunk.start_sec, chunk.end_sec, status="failed"))
                continue
            self._process(chunk)

    def _process(self, chunk: AudioChunk) -> None:
        stat = ChunkStat(chunk.index, chunk.start_sec, chunk.end_sec)
        self.stats.append(stat)
        if self.silence_rms and peak_rms(chunk.pcm) < self.silence_rms:
            stat.status = "silent"
            self._silent_streak += 1
            if self._silent_streak == 2 and self.warn_on_silence:
                self._log("(Hai đoạn liên tiếp gần như im lặng — kiểm tra mic có đang tắt tiếng / chọn nhầm thiết bị không.)")
            return
        self._silent_streak = 0

        backoff = 2.0
        warned = False
        t0 = time.monotonic()
        while True:
            stat.attempts += 1
            try:
                text = self.transcribe_chunk(chunk, self._last_text) or ""
                break
            except RateLimitError as e:
                self.last_error = f"429 — chạm hạn mức ({e})"
                if e.retry_after and e.retry_after > MAX_RATE_LIMIT_WAIT_SEC:
                    # Hết hạn mức ngày/giờ: chờ trong cuộc họp là vô ích → dừng gọi, giữ âm thanh để chép sau.
                    self._fatal = (f"hết hạn mức của {self.label}: phải chờ khoảng {_fmt_wait(e.retry_after)}. "
                                   f"Đổi khâu chép lời (--stt) hoặc nâng gói. Chi tiết: {e}")
                    self._log(f"❌ {self.name}: {self._fatal}")
                    self._fail(chunk, stat)
                    return
                delay = e.retry_after if e.retry_after and e.retry_after > 0 else backoff
                self._log(f"({self.name}: chạm hạn mức 429 — chờ {delay:.0f}s rồi thử lại đoạn {chunk.label})")
            except TransientError as e:
                self.last_error = str(e)
                delay = backoff
                if not warned:
                    self._log(f"({self.name}: lỗi kết nối [{e}] — giữ đoạn {chunk.label} và tự thử lại)")
                    warned = True
            except FatalError as e:
                self._fatal = str(e)
                self._log(f"❌ {self.name}: {e}")
                self._fail(chunk, stat)
                return
            except Exception as e:  # lỗi lạ không được làm sập phiên họp
                delay = backoff
                if not warned:
                    self._log(f"({self.name}: lỗi không rõ [{type(e).__name__}: {e}] — thử lại đoạn {chunk.label})")
                    warned = True
            backoff = min(backoff * 2, self.max_backoff)
            self._wait(delay)
            if self._abort.is_set():
                self._fail(chunk, stat)
                return
        stat.seconds = time.monotonic() - t0
        if warned:
            self._log(f"({self.name}: đã có mạng lại — chép xong đoạn {chunk.label})")
        text = text.strip()
        stat.text = text
        if text:
            self._last_text = text
            if self._on_segment:
                self._on_segment(Segment(text=text, start_sec=chunk.start_sec, chunk_index=chunk.index))

    def _fail(self, chunk: AudioChunk, stat: ChunkStat) -> None:
        stat.status = "failed"
        self._unfinished.append(chunk)
