"""Khâu PHÂN TÍCH: định kỳ đưa đoạn transcript mới cho Claude soi theo hồ sơ deal.

Chỉ Claude phân tích (qua `claude -p`). Không có phương án phân tích bằng model khác.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path

from .alerts import SENT, SENT_LATE, AlertFilter, AlertLog, parse_analysis
from .claude_cli import ClaudeCLI, ClaudeError
from .prompts import analysis_system_prompt, analysis_user_message
from .telegram import Notifier
from .transcript import Transcript

CONTEXT_CHARS = 2000
SLOW_STARTUP_SEC = 8.0


class Analyzer:
    def __init__(self, transcript: Transcript, claude: ClaudeCLI, profile: str, alert_filter: AlertFilter,
                 alert_log: AlertLog, notifier: Notifier, interval_sec: float = 60, min_new_chars: int = 150,
                 log=print, note_path: Path | None = None, on_note=None):
        self.transcript = transcript
        self.claude = claude
        # note_path có giá trị = bật chế độ nhận xét: in lên màn hình và ghi vào file, không gửi Telegram.
        self.note_path = Path(note_path) if note_path else None
        self.on_note = on_note
        self.system_prompt = analysis_system_prompt(profile, with_note=self.note_path is not None)
        self.filter = alert_filter
        self.alert_log = alert_log
        self.notifier = notifier
        self.interval_sec = interval_sec
        self.min_new_chars = min_new_chars
        self._log = log
        self._analyzed_upto = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._slow_hint_shown = False
        self.calls = 0
        self.latencies: list[float] = []

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="analyzer", daemon=True)
        self._thread.start()

    def stop(self, final_pass: bool = False, timeout: float = 150) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)
        if final_pass:
            self.analyze_once(min_new_chars=1)
        self.flush_held(force=True)

    def _loop(self) -> None:
        next_run = time.monotonic() + self.interval_sec
        while not self._stop.wait(1.0):
            try:
                self.flush_held()
                if time.monotonic() >= next_run:
                    self.analyze_once()
                    next_run = time.monotonic() + self.interval_sec
            except Exception as e:  # lỗi lạ không được làm chết vòng soi
                self._log(f"\n(Lỗi vòng phân tích: {type(e).__name__}: {e})")
                next_run = time.monotonic() + self.interval_sec

    def _write_note(self, stamp: str, note: str) -> None:
        self._log(f"💭 Claude: {note}")
        if self.on_note:
            self.on_note(note)
        try:
            with self.note_path.open("a", encoding="utf-8") as f:
                f.write(f"{stamp} | {note}\n")
        except OSError:
            pass

    def flush_held(self, force: bool = False) -> int:
        """Gửi các cảnh báo đã giữ lại vì khoảng nghỉ, khi khoảng nghỉ đã hết."""
        due = self.filter.release_due(force=force)
        if due:
            due.sort(key=lambda a: -a.severity)
            for alert in due:
                self.alert_log.write(alert, SENT_LATE)
            self.notifier.send("\n".join(a.line for a in due))
        return len(due)

    def analyze_once(self, min_new_chars: int | None = None) -> int:
        """Soi phần transcript mới. Trả về số cảnh báo đã gửi; -1 nếu bỏ qua hoặc lỗi."""
        need = self.min_new_chars if min_new_chars is None else min_new_chars
        full = self.transcript.full_text()
        new = full[self._analyzed_upto:]
        # Ghi chú của chương trình (vd "Mất âm thanh") không phải lời nói: không đáng một lượt gọi Claude.
        spoken = "\n".join(l for l in new.splitlines() if "[GHI CHÚ]" not in l)
        if len(spoken.strip()) < need:
            return -1
        context = full[max(0, self._analyzed_upto - CONTEXT_CHARS): self._analyzed_upto]
        user_msg = analysis_user_message(context, new, self.filter.history)
        try:
            result = self.claude.ask(self.system_prompt, user_msg)
        except ClaudeError as e:
            # Không đánh dấu đã soi: lượt sau sẽ soi lại cả đoạn này.
            self._log(f"\n(Lỗi gọi Claude: {e})")
            return -1
        self._analyzed_upto = len(full)
        self.calls += 1
        self.latencies.append(result.seconds)

        alerts, note = parse_analysis(result.text)
        stamp = datetime.now().strftime("%H:%M:%S")
        self._log(f"\n[{stamp}] Claude soi {len(new)} ký tự trong {result.timing()} → {len(alerts)} cảnh báo")
        if self.note_path is not None:
            self._write_note(stamp, note or "(Claude không gửi nhận xét lượt này)")
        overhead = result.overhead_seconds
        if overhead is not None and overhead > SLOW_STARTUP_SEC and not self._slow_hint_shown:
            self._slow_hint_shown = True
            self._log("(Claude Code khởi động chậm — xem mục 'Tối ưu độ trễ' trong HUONG_DAN.md.)")

        decisions = self.filter.process_batch(alerts)
        to_send = []
        for alert, decision in decisions:
            self.alert_log.write(alert, decision)
            if decision == SENT:
                to_send.append(alert)
            else:
                self._log(f"(Không gửi — {decision}: {alert.line})")
        if to_send:
            to_send.sort(key=lambda a: -a.severity)
            self.notifier.send("\n".join(a.line for a in to_send))
        return len(to_send)
