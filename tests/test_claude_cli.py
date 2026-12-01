"""Gói lệnh `claude -p`: cờ dòng lệnh, môi trường, parse JSON, xử lý lỗi (subprocess được mock)."""
import json
import subprocess
from pathlib import Path

import pytest

from meeting_copilot.claude_cli import ClaudeCLI, ClaudeError

OK = {"type": "result", "subtype": "success", "is_error": False, "result": '{"alerts":[]}',
      "duration_ms": 4579, "duration_api_ms": 1557, "total_cost_usd": 0.0085}


class FakeRun:
    def __init__(self, stdout=None, returncode=0, stderr="", exc=None):
        self.stdout = json.dumps(OK) if stdout is None else stdout
        self.returncode, self.stderr, self.exc = returncode, stderr, exc
        self.calls = []

    def __call__(self, cmd, **kw):
        # Chụp lại trạng thái thư mục ngay lúc "chạy" lệnh.
        kw["_cwd_listing"] = sorted(p.name for p in Path(kw["cwd"]).iterdir())
        idx = cmd.index("--system-prompt-file") + 1
        kw["_system_prompt"] = Path(cmd[idx]).read_text(encoding="utf-8")
        self.calls.append((cmd, kw))
        if self.exc:
            raise self.exc
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, self.stderr)


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")

    def make(**kw):
        run = FakeRun(**kw)
        return ClaudeCLI(model="sonnet", runner=run), run
    return make


def test_command_flags(cli):
    c, run = cli()
    with c:
        c.ask("SYSTEM tiếng Việt\ncó xuống dòng", "nội dung")
    cmd, kw = run.calls[0]
    assert cmd[0] == "/usr/bin/claude" and "-p" in cmd
    assert cmd[cmd.index("--output-format") + 1] == "json"
    assert cmd[cmd.index("--model") + 1] == "sonnet"
    assert cmd[cmd.index("--tools") + 1] == ""                 # tắt toàn bộ công cụ
    assert cmd[cmd.index("--setting-sources") + 1] == ""
    assert cmd[cmd.index("--permission-prompts") + 1] == "none"
    assert "--allowedTools" not in cmd                           # mặc định không bật công cụ nào
    for flag in ("--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
        assert flag in cmd
    assert "--bare" not in cmd                                  # --bare bắt buộc API key
    assert "--dangerously-skip-permissions" not in cmd
    assert kw["_system_prompt"] == "SYSTEM tiếng Việt\ncó xuống dòng"
    assert kw["input"] == "nội dung" and kw["encoding"] == "utf-8"   # nội dung đi qua stdin


def test_runs_in_empty_temp_dir_and_cleans_up(cli):
    c, run = cli()
    c.ask("S", "U")
    _, kw = run.calls[0]
    cwd = Path(kw["cwd"])
    assert kw["_cwd_listing"] == []                             # thư mục làm việc trống
    assert cwd.exists()
    c.close()
    assert not cwd.exists()                                     # file prompt (có hồ sơ deal) bị xóa


def test_api_key_is_removed_from_environment(cli, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-khong-duoc-dung")
    monkeypatch.setenv("PATH_GIU_NGUYEN", "1")
    c, run = cli()
    with c:
        c.ask("S", "U")
    env = run.calls[0][1]["env"]
    assert "ANTHROPIC_API_KEY" not in env and env["PATH_GIU_NGUYEN"] == "1"


def test_result_and_latency(cli):
    c, _ = cli()
    with c:
        r = c.ask("S", "U")
    assert r.text == '{"alerts":[]}'
    assert r.api_seconds == pytest.approx(1.557) and r.cost_usd == 0.0085
    assert r.seconds >= 0


def test_timing_text():
    from meeting_copilot.claude_cli import ClaudeResult
    assert ClaudeResult("x", seconds=4.6, api_seconds=1.5).timing() == "4.6s (model 1.5s + khởi động 3.1s)"
    assert ClaudeResult("x", seconds=36.1, api_seconds=42.0).timing() == "36.1s"   # tra web: lượt gọi song song
    assert ClaudeResult("x", seconds=2.0).timing() == "2.0s"


def test_same_system_prompt_reuses_one_file(cli):
    c, run = cli()
    with c:
        c.ask("S1", "a")
        c.ask("S1", "b")
        c.ask("S2", "c")
    files = [cmd[cmd.index("--system-prompt-file") + 1] for cmd, _ in run.calls]
    assert files[0] == files[1] != files[2]


def test_json_after_warning_lines(cli):
    c, _ = cli(stdout="Cảnh báo: phiên bản mới\n" + json.dumps(OK) + "\n")
    with c:
        assert c.ask("S", "U").text == '{"alerts":[]}'


@pytest.mark.parametrize("kw, match", [
    (dict(stdout="không phải json", returncode=1, stderr="boom"), "không trả JSON"),
    (dict(stdout=json.dumps({**OK, "is_error": True, "result": "Invalid API key · Please run /login"})), "đăng nhập"),
    (dict(stdout=json.dumps({**OK, "result": None})), "báo lỗi"),
    (dict(stdout="", returncode=127, stderr=""), "mã thoát 127"),
    (dict(exc=subprocess.TimeoutExpired("claude", 120)), "không trả lời"),
    (dict(exc=OSError("không chạy được")), "Không chạy được"),
])
def test_errors_become_claude_error(cli, kw, match):
    c, _ = cli(**kw)
    with c, pytest.raises(ClaudeError, match=match):
        c.ask("S", "U")


def test_missing_binary_is_reported(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(ClaudeError, match="Cài Claude Code"):
        ClaudeCLI().resolve_binary()
