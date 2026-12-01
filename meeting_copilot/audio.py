"""Nguồn âm thanh: mic laptop hoặc file ghi âm (qua ffmpeg). Luôn là PCM s16le 16 kHz mono."""
from __future__ import annotations

import array
import io
import queue
import shutil
import subprocess
import sys
import threading
import time
import wave
from typing import Callable

SAMPLE_RATE = 16000
BYTES_PER_SEC = SAMPLE_RATE * 2  # int16 mono
BLOCK_MS = 100
BLOCK_BYTES = BYTES_PER_SEC * BLOCK_MS // 1000

Feed = Callable[[bytes], None]


class AudioError(Exception):
    pass


def pcm_to_wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def _rms(samples: array.array) -> float:
    if not samples:
        return 0.0
    return (sum(s * s for s in samples) / len(samples)) ** 0.5


def peak_rms(pcm: bytes, window_sec: float = 0.5, step: int = 8) -> float:
    """Mức âm lượng lớn nhất theo cửa sổ 0,5 giây (0–32768). Lấy mẫu thưa cho nhanh."""
    pcm = pcm[: len(pcm) // 2 * 2]
    if not pcm:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm)
    if sys.byteorder == "big":
        samples.byteswap()
    sub = samples[::step]
    win = max(1, int(SAMPLE_RATE * window_sec / step))
    return max(_rms(sub[i: i + win]) for i in range(0, len(sub), win))


def require_ffmpeg() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise AudioError(
            "Không tìm thấy ffmpeg (cần cho --file và compare). "
            "Mac: brew install ffmpeg — Windows: winget install ffmpeg (rồi mở lại cửa sổ lệnh)."
        )
    return path


def _ffmpeg_cmd(path: str) -> list[str]:
    return [require_ffmpeg(), "-nostdin", "-loglevel", "error", "-i", path,
            "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-"]


def decode_file(path: str) -> bytes:
    """Giải mã toàn bộ file ghi âm thành PCM (dùng cho compare)."""
    proc = subprocess.run(_ffmpeg_cmd(path), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0 or not proc.stdout:
        err = proc.stderr.decode("utf-8", "replace").strip()[:300]
        raise AudioError(f"ffmpeg không đọc được file {path}: {err or 'không có âm thanh'}")
    return proc.stdout


class FileSource:
    """Phát file ghi âm theo thời gian thực (hoặc nhanh hơn với speed > 1)."""

    def __init__(self, path: str, speed: float = 1.0):
        self.path = path
        self.speed = max(0.1, speed)

    def run(self, feed: Feed, stop: threading.Event) -> None:
        proc = subprocess.Popen(_ffmpeg_cmd(self.path), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        print(f"▶️  Phát thử file {self.path} (tốc độ x{self.speed:g})", flush=True)
        got_audio = False
        next_t = time.monotonic()
        try:
            while not stop.is_set():
                block = proc.stdout.read(BLOCK_BYTES)
                if not block:
                    break
                got_audio = True
                feed(block)
                next_t += BLOCK_MS / 1000 / self.speed
                delay = next_t - time.monotonic()
                if delay > 0:
                    stop.wait(delay)
        finally:
            if proc.poll() is None:
                proc.kill()
            err = proc.stderr.read().decode("utf-8", "replace").strip() if proc.stderr else ""
            proc.wait()
        if not got_audio:
            raise AudioError(f"ffmpeg không đọc được file {self.path}: {err[:300] or 'không có âm thanh'}")


class MicSource:
    """Thu từ mic qua PortAudio (thư viện sounddevice)."""

    def __init__(self, device=None):
        self.device = device

    def run(self, feed: Feed, stop: threading.Event) -> None:
        sd = _import_sounddevice()
        q: queue.Queue[bytes] = queue.Queue()
        overflow = {"n": 0}

        def callback(indata, frames, time_info, status):
            if status and status.input_overflow:
                overflow["n"] += 1
            q.put(bytes(indata))

        try:
            stream = sd.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                                       blocksize=SAMPLE_RATE * BLOCK_MS // 1000,
                                       callback=callback, device=self.device)
        except Exception as e:
            raise AudioError(f"Không mở được mic ({e}). Chạy với --list-devices để xem danh sách mic.") from e
        with stream:
            print("🎙  Đang thu âm từ mic... (gõ q + Enter để kết thúc)", flush=True)
            while not stop.is_set():
                try:
                    feed(q.get(timeout=0.2))
                except queue.Empty:
                    continue
        while not q.empty():
            feed(q.get_nowait())
        if overflow["n"]:
            print(f"(Mic bị tràn bộ đệm {overflow['n']} lần — máy có thể đang quá tải.)")


def _import_sounddevice():
    try:
        import sounddevice as sd  # import muộn để --file / compare chạy được khi chưa có PortAudio
    except (ImportError, OSError) as e:
        raise AudioError(
            f"Chưa dùng được thư viện thu âm sounddevice/PortAudio ({e}). "
            "Mac: brew install portaudio rồi pip install sounddevice."
        ) from e
    return sd


def list_devices() -> str:
    return str(_import_sounddevice().query_devices())
