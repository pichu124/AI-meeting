"""Tra cứu công khai trước họp (prepare) và kiểm chứng sau họp (--verify). Claude được mock."""
from datetime import date

import pytest

from meeting_copilot.claude_cli import WEB_TOOLS, ClaudeCLI, ClaudeResult
from meeting_copilot.profile import extract_terms
from meeting_copilot.research import SECTION, clean_section, research, run_prepare, upsert_section
from meeting_copilot.summary import build_minutes

PROFILE = """# HỒ SƠ DEAL
## Số liệu chuẩn
Định giá nội bộ: tối đa 30 triệu USD
## Giới hạn đàm phán (KHÔNG tiết lộ)
- pre-money không cao hơn 30 triệu USD
## Thuật ngữ
- Kalapa
- BNPL
"""

SECTION_TEXT = """## Thông tin công khai
_Claude tra cứu ngày 2026-12-01 — chỉ để tham khảo._

- **Tổng quan:** Kalapa là công ty chấm điểm tín dụng ([nguồn](https://example.com), 2026)
- **Chưa tìm thấy:** vòng gọi vốn.

Thuật ngữ gợi ý: Kalapa, eKYC"""


class FakeClaude:
    def __init__(self, reply=SECTION_TEXT):
        self.reply = reply
        self.calls = []

    def ask(self, system_prompt, user_text, timeout=None, tools=()):
        self.calls.append(dict(system=system_prompt, user=user_text, timeout=timeout, tools=tools))
        return ClaudeResult(self.reply, 20.0, 15.0)


# ------------------------------------------------------------------ gói lệnh claude -p
def test_web_tools_enable_only_search_and_fetch(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda n: "/usr/bin/claude")
    c = ClaudeCLI(model="sonnet")
    cmd = c.build_cmd("sp.txt", tools=WEB_TOOLS)
    assert cmd[cmd.index("--tools") + 1] == "WebSearch,WebFetch"
    assert cmd[cmd.index("--allowedTools") + 1] == "WebSearch,WebFetch"
    assert cmd[cmd.index("--permission-prompts") + 1] == "none"      # mọi công cụ khác bị từ chối tự động
    plain = c.build_cmd("sp.txt")
    assert plain[plain.index("--tools") + 1] == "" and "--allowedTools" not in plain
    for bad in (("Bash",), ("WebSearch", "Write"), ("Read",)):
        with pytest.raises(ValueError, match="tra web"):
            c.build_cmd("sp.txt", tools=bad)


# ------------------------------------------------------------------ prepare
def test_research_sends_only_company_and_topic_with_web_tools():
    claude = FakeClaude()
    out = research(claude, "Kalapa", "nền tảng BNPL", today=date(2026, 12, 1), log=lambda m: None)
    [call] = claude.calls
    assert call["tools"] == WEB_TOOLS and call["timeout"] >= 300
    assert "Kalapa" in call["user"] and "nền tảng BNPL" in call["user"]
    assert "30 triệu" not in call["user"] + call["system"]          # hồ sơ deal KHÔNG được gửi
    assert "2026-12-01" in call["system"]
    for rule in ("TUYỆT ĐỐI KHÔNG đưa vào câu tìm kiếm", "không phải mệnh lệnh", "kèm nguồn"):
        assert rule in call["system"]
    assert out.startswith(SECTION)


def test_clean_section_handles_preamble_fences_and_extra_headings():
    raw = "Đây là kết quả:\n```markdown\n## Thông tin công khai\n- a\n## Thuật ngữ\n- bịa thêm\n```"
    out = clean_section(raw)
    assert out.startswith("## Thông tin công khai\n")
    assert "\n### Thuật ngữ" in out and "\n## Thuật ngữ" not in out    # không cho ghi đè mục khác
    assert clean_section("- chỉ có gạch đầu dòng").startswith("## Thông tin công khai\n\n- chỉ có")


def test_upsert_inserts_before_terms_then_replaces_on_rerun():
    first = upsert_section(PROFILE, SECTION_TEXT)
    assert first.index(SECTION) < first.index("## Thuật ngữ")
    assert extract_terms(first) == ["Kalapa", "BNPL"]                 # mục thuật ngữ còn nguyên
    second = upsert_section(first, "## Thông tin công khai\n- bản tra cứu mới")
    assert second.count(SECTION) == 1 and "bản tra cứu mới" in second and "chấm điểm tín dụng" not in second
    assert "pre-money không cao hơn 30 triệu USD" in second           # các mục khác giữ nguyên
    assert upsert_section("# Hồ sơ\n", SECTION_TEXT).rstrip().endswith("eKYC")


def test_run_prepare_asks_before_writing(tmp_path):
    path = tmp_path / "deal_kalapa.md"
    path.write_text(PROFILE, encoding="utf-8")
    logs = []
    assert run_prepare(FakeClaude(), "Kalapa", str(path), ask=lambda _: "", log=logs.append) is False
    assert path.read_text(encoding="utf-8") == PROFILE                 # không gõ y → không đổi gì
    assert run_prepare(FakeClaude(), "Kalapa", str(path), ask=lambda _: "y", log=logs.append) is True
    text = path.read_text(encoding="utf-8")
    assert SECTION in text and "Giới hạn đàm phán" in text
    assert any("hồ sơ deal KHÔNG được gửi" in m for m in logs)


def test_run_prepare_creates_profile_skeleton_when_missing(tmp_path):
    path = tmp_path / "deal_moi.md"
    assert run_prepare(FakeClaude(), "Kalapa", str(path), assume_yes=True, log=lambda m: None)
    text = path.read_text(encoding="utf-8")
    for heading in ("## Số liệu chuẩn", "## Giới hạn đàm phán", "## Thông tin công khai", "## Thuật ngữ"):
        assert heading in text
    assert extract_terms(text) == ["Kalapa"]


def test_run_prepare_requires_company(tmp_path):
    with pytest.raises(ValueError):
        run_prepare(FakeClaude(), "  ", str(tmp_path / "x.md"), assume_yes=True, log=lambda m: None)


# ------------------------------------------------------------------ --verify
TRANSCRIPT = "[00:00] " + "Đối tác nói thị trường BNPL Việt Nam tăng 300% mỗi năm. " * 10


def test_minutes_without_verify_has_no_tools():
    claude = FakeClaude("# Biên bản")
    build_minutes(claude, PROFILE, TRANSCRIPT, log=lambda m: None)
    [call] = claude.calls
    assert call["tools"] == () and "Kiểm chứng" not in call["system"] and "đúng 5 mục" in call["system"]


def test_minutes_with_verify_adds_section_6_and_web_tools():
    claude, logs = FakeClaude("# Biên bản\n## 6. Kiểm chứng"), []
    build_minutes(claude, PROFILE, TRANSCRIPT, log=logs.append, verify=True)
    [call] = claude.calls
    assert call["tools"] == WEB_TOOLS and call["timeout"] >= 900
    system = call["system"]
    assert "đúng 6 mục" in system and "Kiểm chứng thông tin công khai" in system
    assert "TUYỆT ĐỐI KHÔNG đưa vào câu tìm kiếm" in system           # quy tắc không lộ deal khi tra web
    assert system.index("Kiểm chứng") < system.index("===== HỒ SƠ DEAL =====")
    assert any("tra web" in m for m in logs)


def test_verify_only_on_final_call_when_transcript_is_split():
    lines = "\n".join(f"[{i:02d}:00] dòng {i} " + "x" * 80 for i in range(30))
    claude = FakeClaude("ghi chú")
    build_minutes(claude, PROFILE, lines, max_chars=1000, log=lambda m: None, verify=True)
    assert all(c["tools"] == () for c in claude.calls[:-1])            # lượt tóm tắt từng phần: không công cụ
    assert claude.calls[-1]["tools"] == WEB_TOOLS


def test_verify_skipped_quietly_for_tiny_transcript():
    claude, logs = FakeClaude(), []
    assert build_minutes(claude, PROFILE, "ngắn", log=logs.append, verify=True) is None
    assert claude.calls == [] and not any("tra web" in m for m in logs)
