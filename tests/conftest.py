import math
import struct

import pytest

from meeting_copilot.audio import BYTES_PER_SEC, SAMPLE_RATE
from meeting_copilot.stt.base import ChunkedTranscriber


def tone(seconds: float, amplitude: int = 8000, freq: float = 440.0) -> bytes:
    """PCM s16le 16 kHz mono: một âm đơn (đủ to để không bị coi là im lặng)."""
    n = int(seconds * SAMPLE_RATE)
    return b"".join(struct.pack("<h", int(amplitude * math.sin(2 * math.pi * freq * i / SAMPLE_RATE)))
                    for i in range(n))


def silence(seconds: float) -> bytes:
    return b"\x00" * (int(seconds * BYTES_PER_SEC) // 2 * 2)


class FakeTranscriber(ChunkedTranscriber):
    """Khâu chép lời giả: trả lời theo kịch bản, không gọi mạng."""
    name = "fake"
    model = "m1"

    def __init__(self, script=None, **kw):
        kw.setdefault("wait", lambda s: self.waits.append(s))
        kw.setdefault("log", lambda m: self.logs.append(m))
        self.waits: list[float] = []
        self.logs: list[str] = []
        self.calls: list[tuple[int, str]] = []
        self.script = list(script or [])
        super().__init__(**kw)

    def transcribe_chunk(self, chunk, prev_text):
        self.calls.append((chunk.index, prev_text))
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return f"đoạn {chunk.index}"


@pytest.fixture
def audio():
    class _A:
        tone = staticmethod(tone)
        silence = staticmethod(silence)
    return _A
