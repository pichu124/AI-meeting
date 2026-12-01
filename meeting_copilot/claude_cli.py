"""Gói lệnh `claude -p` (Claude Code chế độ headless) — khâu PHÂN TÍCH duy nhất.

Dùng gói Claude đang đăng nhập trong Claude Code; KHÔNG dùng Anthropic API key
(biến ANTHROPIC_API_KEY bị gỡ khỏi môi trường của tiến trình con để chắc chắn điều đó).
Lệnh chỉ trả lời văn bản: tắt hết công cụ, MCP, lệnh gạch chéo, cấu hình dự án,
không lưu phiên, và chạy trong một thư mục tạm trống.

Cờ đã kiểm tra với Claude Code 2.1.x (`claude --help`):
  -p --output-format json --model M --system-prompt-file F --tools ""
  --strict-mcp-config --setting-sources "" --disable-slash-commands --no-session-persistence
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

# Công cụ duy nhất được phép bật: tra cứu web (chỉ đọc). Không bao giờ bật công cụ đọc/ghi file hay chạy lệnh.
WEB_TOOLS = ("WebSearch", "WebFetch")

# Biến môi trường khiến Claude Code tính tiền qua API thay vì gói đang dùng.
_API_KEY_ENV = ("ANTHROPIC_API_KEY",)


class ClaudeError(Exception):
    pass


@dataclass
class ClaudeResult:
    text: str
    seconds: float          # tổng thời gian chờ (gồm khởi động Claude Code)
    api_seconds: float | None = None   # riêng thời gian model trả lời
    cost_usd: float | None = None
    raw: dict = field(default_factory=dict, repr=False)

    @property
    def overhead_seconds(self) -> float | None:
        return None if self.api_seconds is None else max(0.0, self.seconds - self.api_seconds)

    def timing(self) -> str:
        # Khi Claude tra web, các lượt gọi chạy song song nên thời gian model có thể lớn hơn tổng thời gian chờ.
        if self.api_seconds is None or self.api_seconds > self.seconds:
            return f"{self.seconds:.1f}s"
        return f"{self.seconds:.1f}s (model {self.api_seconds:.1f}s + khởi động {self.overhead_seconds:.1f}s)"


class ClaudeCLI:
    def __init__(self, model: str = "sonnet", binary: str = "claude", timeout: float = 120.0,
                 runner=subprocess.run):
        self.model = model
        self.binary = binary
        self.timeout = timeout
        self._runner = runner
        self._tmp: tempfile.TemporaryDirectory | None = None
        self._prompt_files: dict[str, Path] = {}

    # ---- vòng đời thư mục tạm ----
    def _dirs(self) -> tuple[Path, Path]:
        if self._tmp is None:
            self._tmp = tempfile.TemporaryDirectory(prefix="meeting_copilot_")
            root = Path(self._tmp.name)
            (root / "empty").mkdir()    # thư mục làm việc TRỐNG của claude
            (root / "prompts").mkdir()  # file system prompt (có hồ sơ deal) — xóa khi đóng
        root = Path(self._tmp.name)
        return root / "empty", root / "prompts"

    def close(self) -> None:
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None
            self._prompt_files.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---- lệnh ----
    def resolve_binary(self) -> str:
        path = shutil.which(self.binary)
        if not path:
            raise ClaudeError(
                f"Không tìm thấy lệnh `{self.binary}`. Cài Claude Code và đăng nhập bằng gói Claude "
                f"(chạy `claude` một lần), hoặc đặt CLAUDE_BIN trong .env trỏ tới file chạy."
            )
        return path

    def build_cmd(self, system_prompt_file: str | os.PathLike, binary: str | None = None,
                  tools: tuple[str, ...] = ()) -> list[str]:
        bad = set(tools) - set(WEB_TOOLS)
        if bad:
            raise ValueError(f"Chỉ được bật công cụ tra web, không được bật: {sorted(bad)}")
        tool_list = ",".join(tools)
        cmd = [
            binary or self.binary,
            "-p",
            "--output-format", "json",
            "--model", self.model,
            "--system-prompt-file", str(system_prompt_file),
            # Mặc định không công cụ nào (không đọc/ghi file, không chạy lệnh). Khi cần tra cứu công khai
            # thì chỉ bật WebSearch/WebFetch; mọi thứ khác bị từ chối tự động (--permission-prompts none).
            "--tools", tool_list,
        ]
        if tools:
            cmd += ["--allowedTools", tool_list]
        cmd += [
            "--permission-prompts", "none",
            "--strict-mcp-config",            # không nạp MCP server nào
            "--setting-sources", "",          # bỏ qua cấu hình user/project/local (hook, quyền...)
            "--disable-slash-commands",
            "--no-session-persistence",       # không lưu hội thoại (dữ liệu deal) xuống đĩa
        ]
        return cmd

    def _system_file(self, system_prompt: str) -> Path:
        path = self._prompt_files.get(system_prompt)
        if path is None or not path.exists():
            _, prompts = self._dirs()
            path = prompts / f"system_{len(self._prompt_files)}.txt"
            path.write_text(system_prompt, encoding="utf-8")
            self._prompt_files[system_prompt] = path
        return path

    def ask(self, system_prompt: str, user_text: str, timeout: float | None = None,
            tools: tuple[str, ...] = ()) -> ClaudeResult:
        """Gọi Claude một lượt: system prompt + nội dung (qua stdin) → văn bản trả lời.

        `tools` để trống = không công cụ nào. Chỉ chấp nhận WEB_TOOLS (tra cứu thông tin công khai).
        """
        workdir, _ = self._dirs()
        cmd = self.build_cmd(self._system_file(system_prompt), binary=self.resolve_binary(), tools=tools)
        env = {k: v for k, v in os.environ.items() if k not in _API_KEY_ENV}
        t0 = time.monotonic()
        try:
            proc = self._runner(cmd, input=user_text, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", cwd=str(workdir), env=env,
                                timeout=timeout or self.timeout)
        except subprocess.TimeoutExpired as e:
            raise ClaudeError(f"claude -p quá {timeout or self.timeout:.0f}s không trả lời.") from e
        except OSError as e:
            raise ClaudeError(f"Không chạy được claude: {e}") from e
        seconds = time.monotonic() - t0
        return self.parse_output(proc.stdout or "", proc.stderr or "", proc.returncode, seconds)

    @staticmethod
    def parse_output(stdout: str, stderr: str, returncode: int, seconds: float) -> ClaudeResult:
        data = None
        out = stdout.strip()
        if out:
            try:
                data = json.loads(out)
            except json.JSONDecodeError:
                # Phòng khi có dòng cảnh báo chen trước JSON: lấy dòng JSON cuối cùng.
                for line in reversed(out.splitlines()):
                    line = line.strip()
                    if line.startswith("{"):
                        try:
                            data = json.loads(line)
                            break
                        except json.JSONDecodeError:
                            continue
        if not isinstance(data, dict):
            detail = (stderr.strip() or out)[:300] or f"mã thoát {returncode}"
            raise ClaudeError(f"claude -p không trả JSON: {detail}")
        result = data.get("result")
        if data.get("is_error") or returncode != 0 or not isinstance(result, str):
            detail = result if isinstance(result, str) and result else (stderr.strip()[:300] or data.get("subtype"))
            hint = ""
            if isinstance(detail, str) and ("login" in detail.lower() or "auth" in detail.lower()):
                hint = " → Mở terminal chạy `claude` và đăng nhập bằng gói Claude."
            raise ClaudeError(f"claude -p báo lỗi: {detail}{hint}")
        api_ms = data.get("duration_api_ms")
        return ClaudeResult(
            text=result,
            seconds=seconds,
            api_seconds=api_ms / 1000 if isinstance(api_ms, (int, float)) else None,
            cost_usd=data.get("total_cost_usd"),
            raw=data,
        )
