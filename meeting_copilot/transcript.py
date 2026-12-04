"""Transcript tích lũy: ghép các đoạn chép lời, bỏ phần trùng do chồng lấn."""
from __future__ import annotations

import re
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path

_ANY_LABEL = re.compile(r"\[Người [^\]\n]{1,20}\]")
_ANY_LABEL_SPLIT = re.compile(r"(\[Người [^\]\n]{1,20}\])")
_NOT_WORD = re.compile(r"[^\w]+", re.UNICODE)
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+|\n+")


def _norm(word: str) -> str:
    return _NOT_WORD.sub("", unicodedata.normalize("NFC", word).casefold())


def fmt_time(seconds: float | None) -> str:
    if seconds is None:
        return "--:--"
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def merge_overlap(prev: str, new: str, max_words: int = 14, max_skip: int = 2) -> str:
    """Bỏ phần đầu của `new` nếu nó lặp lại phần cuối của `prev`.

    Hai đoạn âm thanh liền nhau chồng lấn 1–2 giây nên vài chữ cuối đoạn trước
    thường xuất hiện lại ở đầu đoạn sau. So khớp theo chữ (bỏ dấu câu, hoa/thường),
    cho phép lệch tối đa `max_skip` chữ ở mỗi phía vì máy chép lời hay cắt cụt
    chữ ở ranh giới. Nhãn người nói (vd `[Người A]`) không tham gia so khớp và
    được giữ lại: phần còn lại mang nhãn gần nhất đứng trước nó.
    """
    if not new or not new.strip():
        return ""
    if not prev or not prev.strip():
        return new.strip()

    prev_norm = [n for n in (_norm(w) for w in _ANY_LABEL.sub(" ", prev).split()) if n]
    prev_norm = prev_norm[-(max_words + max_skip):]

    # Tách `new` thành token; nhãn người nói là token riêng, không có dạng chuẩn hóa.
    tokens: list[tuple[str, bool]] = []  # (chữ, là_nhãn)
    for part in _ANY_LABEL_SPLIT.split(new.strip()):
        if not part:
            continue
        if _ANY_LABEL.fullmatch(part):
            tokens.append((part, True))
        else:
            tokens.extend((w, False) for w in part.split())
    words = [(i, _norm(w)) for i, (w, is_label) in enumerate(tokens) if not is_label]
    words = [(i, n) for i, n in words if n][: max_words + max_skip]
    if not prev_norm or not words:
        return _join(tokens)

    best: tuple[int, int, int] | None = None  # (k, -(i+j), cắt tới token nào)
    for k in range(min(max_words, len(prev_norm), len(words)), 0, -1):
        for i in range(0, max_skip + 1):  # bỏ i chữ cuối của prev
            if k + i > len(prev_norm):
                break
            tail = prev_norm[len(prev_norm) - i - k: len(prev_norm) - i]
            for j in range(0, max_skip + 1):  # bỏ j chữ đầu của new
                if j + k > len(words):
                    break
                if k == 1 and (i or j):
                    continue  # trùng 1 chữ chỉ tin khi khớp sát ranh giới
                if tail == [n for _, n in words[j: j + k]]:
                    cand = (k, -(i + j), words[j + k - 1][0] + 1)
                    if best is None or cand[:2] > best[:2]:
                        best = cand
        if best is not None:
            break
    if best is None:
        return _join(tokens)
    cut = best[2]
    rest = tokens[cut:]
    while rest and not rest[0][1] and not _norm(rest[0][0]):
        rest = rest[1:]  # dấu câu mồ côi sau chỗ cắt
    if not any(not is_label for _, is_label in rest):
        return ""
    if not rest[0][1]:
        # Phần còn lại thuộc lượt nói của nhãn gần nhất nằm trong phần bị cắt.
        labels = [w for w, is_label in tokens[:cut] if is_label]
        if labels:
            rest = [(labels[-1], True)] + rest
    return _join(rest)


def _join(tokens: list[tuple[str, bool]]) -> str:
    """Ghép token lại; mỗi nhãn người nói (trừ nhãn đầu) bắt đầu một dòng mới."""
    out = ""
    for word, is_label in tokens:
        if not out:
            out = word
        elif is_label:
            out += "\n" + word
        else:
            out += " " + word
    return out.strip()


def last_sentences(text: str, n: int = 2, max_chars: int = 400) -> str:
    """1–2 câu cuối của đoạn trước, dùng làm ngữ cảnh cho đoạn sau."""
    text = (text or "").strip()
    if not text:
        return ""
    parts = [p.strip() for p in _SENTENCE_END.split(text) if p and p.strip()]
    out = " ".join(parts[-n:]) if parts else text
    return out[-max_chars:].strip()


@dataclass
class _Entry:
    start_sec: float | None
    speaker: str | None
    text: str


class Transcript:
    """Gom lời chép thành transcript; an toàn khi nhiều luồng cùng ghi/đọc."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else None
        self._entries: list[_Entry] = []
        self._last_chunk = ""   # lời chép đoạn trước, để bỏ phần trùng do chồng lấn (bỏ qua ghi chú)
        self._lock = threading.RLock()

    # ---- ghi ----
    def add_chunk(self, text: str, start_sec: float | None = None) -> str:
        """Thêm kết quả chép của một đoạn âm thanh (Groq/Gemini). Trả về phần mới thực sự."""
        with self._lock:
            fresh = merge_overlap(self._last_chunk, text or "")
            if not fresh:
                return ""
            self._last_chunk = fresh
            self._entries.append(_Entry(start_sec, None, fresh))
            return self._render(self._entries[-1])

    def add_note(self, text: str, start_sec: float | None = None) -> str:
        """Ghi chú của chương trình (vd "[GHI CHÚ] Mất âm thanh 12:05–12:48"), không phải lời nói."""
        with self._lock:
            self._entries.append(_Entry(start_sec, None, f"[GHI CHÚ] {text.strip()}"))
            return self._render(self._entries[-1])

    def add_turn(self, text: str, speaker: str | None, start_sec: float | None = None) -> str:
        """Thêm lời chép dạng luồng (Soniox): nối vào lượt nói hiện tại nếu cùng người nói."""
        if not text:
            return ""
        with self._lock:
            if self._entries and speaker is not None and self._entries[-1].speaker == speaker:
                self._entries[-1].text += text
                return text
            self._entries.append(_Entry(start_sec, speaker, text.lstrip()))
            return "\n" + self._render(self._entries[-1])

    def add_segment(self, seg) -> str:
        """Nhận `Segment` từ bất kỳ khâu chép lời nào."""
        if getattr(seg, "speaker", None) is not None:
            return self.add_turn(seg.text, seg.speaker, seg.start_sec)
        return self.add_chunk(seg.text, seg.start_sec)

    # ---- đọc ----
    @staticmethod
    def _render(e: _Entry) -> str:
        who = f"[Người {e.speaker}] " if e.speaker is not None else ""
        return f"[{fmt_time(e.start_sec)}] {who}{e.text.strip()}"

    def full_text(self) -> str:
        with self._lock:
            return "\n".join(self._render(e) for e in self._entries if e.text.strip())

    def last_line(self) -> str:
        with self._lock:
            return self._render(self._entries[-1]) if self._entries else ""

    def tail_text(self) -> str:
        with self._lock:
            return self._entries[-1].text if self._entries else ""

    def __len__(self) -> int:
        return len(self.full_text())

    def save(self) -> None:
        if not self.path:
            return
        text = self.full_text()
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            tmp.write_text(text + ("\n" if text else ""), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            # Windows đôi khi khóa file (antivirus, đang mở xem) — ghi thẳng, lần sau ghi lại.
            try:
                self.path.write_text(text + ("\n" if text else ""), encoding="utf-8")
            except OSError:
                pass
