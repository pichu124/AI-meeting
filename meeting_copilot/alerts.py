"""Cảnh báo: parse JSON từ Claude, lọc (mức độ / trùng / khoảng nghỉ), ghi log."""
from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable

from .prompts import ALERT_TYPES

ICONS = {"SAI_SO": "⚠️", "THIEU_CAN_CU": "❓", "CHAM_GIOI_HAN": "🛑", "GOI_Y": "💬"}
MAX_MESSAGE_WORDS = 20
_NOT_WORD = re.compile(r"[\W_]+", re.UNICODE)

# Lý do không gửi
SENT = "gửi"
LOW_SEVERITY = "dưới mức tối thiểu"
DUPLICATE = "trùng"
HELD = "giữ lại, gửi khi hết khoảng nghỉ"
SENT_LATE = "gửi sau khoảng nghỉ"


@dataclass
class Alert:
    type: str
    severity: int
    message: str
    quote: str = ""

    @property
    def line(self) -> str:
        return f"{ICONS.get(self.type, '•')} {self.message}"


def _iter_json_objects(raw: str):
    """Tìm mọi đối tượng JSON trong chuỗi, kể cả khi model viết kèm chữ thừa hoặc khối ```."""
    decoder = json.JSONDecoder()
    i = raw.find("{")
    while i != -1:
        try:
            obj, end = decoder.raw_decode(raw, i)
        except json.JSONDecodeError:
            i = raw.find("{", i + 1)
            continue
        yield obj
        i = raw.find("{", end)


MAX_NOTE_CHARS = 400


def parse_analysis(raw: str) -> tuple[list[Alert], str]:
    """Đọc `{"alerts":[...], "note":"..."}` từ câu trả lời của Claude → (cảnh báo, nhận xét)."""
    if not raw or not raw.strip():
        return [], ""
    for obj in _iter_json_objects(raw):
        if isinstance(obj, dict) and isinstance(obj.get("alerts"), list):
            note = obj.get("note")
            note = " ".join(note.split())[:MAX_NOTE_CHARS] if isinstance(note, str) else ""
            return _alerts_from(obj["alerts"]), note
    return [], ""


def parse_alerts(raw: str) -> list[Alert]:
    """Đọc `{"alerts":[...]}` từ câu trả lời của Claude. Không parse được → danh sách rỗng."""
    return parse_analysis(raw)[0]


def _alerts_from(items: list) -> list[Alert]:
    out: list[Alert] = []
    for a in items:
        if not isinstance(a, dict):
            continue
        message = " ".join(str(a.get("message") or "").split())
        if not message:
            continue
        try:
            severity = int(a.get("severity", 1))
        except (TypeError, ValueError):
            severity = 1
        severity = min(3, max(1, severity))
        kind = str(a.get("type") or "").strip().upper()
        if kind not in ALERT_TYPES:
            kind = "GOI_Y"
        words = message.split()
        if len(words) > MAX_MESSAGE_WORDS:
            message = " ".join(words[:MAX_MESSAGE_WORDS]) + "…"
        quote = " ".join(str(a.get("quote") or "").split())[:300]
        out.append(Alert(kind, severity, message, quote))
    return out


def _key(text: str) -> str:
    return _NOT_WORD.sub(" ", unicodedata.normalize("NFC", text).casefold()).strip()


class AlertFilter:
    """Quyết định cảnh báo nào được gửi đi.

    - Dưới MIN_SEVERITY → không gửi.
    - Trùng (giống hệt hoặc gần giống cảnh báo đã thấy) → không gửi.
    - Mức 3 luôn được gửi ngay. Mức thấp hơn phải cách lần rung trước ít nhất ALERT_COOLDOWN_SEC:
      nếu chưa đủ thì được GIỮ LẠI và gửi khi hết khoảng nghỉ (không bị mất).
      Các cảnh báo trong CÙNG một lượt soi được gửi chung một lần rung.
    """

    def __init__(self, min_severity: int = 2, cooldown_sec: float = 60,
                 clock: Callable[[], float] = time.monotonic, similarity: float = 0.85):
        self.min_severity = min_severity
        self.cooldown_sec = cooldown_sec
        self._clock = clock
        self._similarity = similarity
        self._seen: list[str] = []
        self._last_push: float | None = None
        self._held: list[Alert] = []
        self.history: list[str] = []  # message đã thấy — đưa lại cho Claude để khỏi lặp

    def _is_duplicate(self, alert: Alert) -> bool:
        key = _key(alert.message)
        for old in self._seen:
            if key == old or SequenceMatcher(None, key, old).ratio() >= self._similarity:
                return True
        return False

    def process_batch(self, alerts: list[Alert]) -> list[tuple[Alert, str]]:
        """Trả về [(cảnh báo, quyết định)] theo đúng thứ tự đầu vào."""
        now = self._clock()
        in_cooldown = self._last_push is not None and now - self._last_push < self.cooldown_sec
        decisions: list[tuple[Alert, str]] = []
        pushed = False
        for alert in alerts:
            if self._is_duplicate(alert):
                decisions.append((alert, DUPLICATE))
                continue
            self._seen.append(_key(alert.message))
            self.history.append(alert.message)
            if alert.severity < self.min_severity:
                decisions.append((alert, LOW_SEVERITY))
            elif alert.severity < 3 and in_cooldown:
                decisions.append((alert, HELD))
                self._held.append(alert)
            else:
                decisions.append((alert, SENT))
                pushed = True
        if pushed:
            self._last_push = now
        return decisions

    def release_due(self, force: bool = False) -> list[Alert]:
        """Các cảnh báo đang giữ mà nay đã hết khoảng nghỉ — gọi định kỳ rồi gửi chung một lần rung."""
        if not self._held:
            return []
        now = self._clock()
        if not force and self._last_push is not None and now - self._last_push < self.cooldown_sec:
            return []
        due, self._held = self._held, []
        self._last_push = now
        return due


class AlertLog:
    """Ghi MỌI cảnh báo (kể cả loại không gửi) vào canh_bao.log."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def write(self, alert: Alert, decision: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        if decision == SENT:
            status = "ĐÃ GỬI"
        elif decision == SENT_LATE:
            status = "ĐÃ GỬI (sau khoảng nghỉ)"
        elif decision == HELD:
            status = "CHƯA GỬI (giữ lại tới hết khoảng nghỉ)"
        else:
            status = f"KHÔNG GỬI ({decision})"
        line = (f"{stamp} | mức {alert.severity} | {alert.type} | {status} | "
                f"{alert.line} | trích: {alert.quote}\n")
        try:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass
