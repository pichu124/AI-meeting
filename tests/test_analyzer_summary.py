"""Vòng phân tích (Claude giả) và biên bản sau họp."""
from meeting_copilot.alerts import AlertFilter, AlertLog
from meeting_copilot.analyzer import Analyzer
from meeting_copilot.claude_cli import ClaudeError, ClaudeResult
from meeting_copilot.summary import build_minutes, split_transcript
from meeting_copilot.telegram import Notifier
from meeting_copilot.transcript import Transcript

PROFILE = "## Số liệu chuẩn\nLNST 2025: 72 tỷ đồng\n## Thuật ngữ\n- Công ty ABC\n"


class FakeClaude:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def ask(self, system_prompt, user_text, timeout=None):
        self.calls.append((system_prompt, user_text))
        r = self.replies.pop(0) if self.replies else '{"alerts":[]}'
        if isinstance(r, Exception):
            raise r
        return ClaudeResult(text=r, seconds=4.6, api_seconds=1.5)


class FakeNotifier(Notifier):
    def __init__(self):
        self.sent = []
        self.enabled = True

    def send(self, text):
        self.sent.append(text)
        return True


def make(tmp_path, *replies, **kw):
    transcript = Transcript()
    claude = FakeClaude(*replies)
    notifier = FakeNotifier()
    logs = []
    a = Analyzer(transcript, claude, PROFILE, AlertFilter(2, 60), AlertLog(tmp_path / "canh_bao.log"),
                 notifier, interval_sec=60, min_new_chars=kw.get("min_new_chars", 20), log=logs.append)
    return a, transcript, claude, notifier, logs


ALERT = '{"alerts":[{"type":"SAI_SO","severity":3,"message":"Họ nói LNST 90 tỷ ≠ hồ sơ 72 tỷ","quote":"lợi nhuận 90 tỷ"}]}'


def test_skips_until_enough_new_text(tmp_path):
    a, t, claude, _, _ = make(tmp_path, min_new_chars=150)
    t.add_chunk("ngắn quá", 0)
    assert a.analyze_once() == -1 and claude.calls == []


def test_sends_profile_context_new_text_and_previous_alerts(tmp_path):
    a, t, claude, notifier, logs = make(tmp_path, ALERT, '{"alerts":[]}')
    t.add_chunk("Lợi nhuận sau thuế năm 2025 của chúng tôi là 90 tỷ đồng.", 0)
    assert a.analyze_once() == 1
    system, user = claude.calls[0]
    assert "IM LẶNG LÀ MẶC ĐỊNH" in system and "LNST 2025: 72 tỷ đồng" in system   # prompt + hồ sơ deal
    assert "(đầu cuộc họp)" in user and "90 tỷ đồng" in user and "(chưa có)" in user
    assert notifier.sent == ["⚠️ Họ nói LNST 90 tỷ ≠ hồ sơ 72 tỷ"]
    assert any("4.6s" in m and "1 cảnh báo" in m for m in logs)                    # in độ trễ mỗi lần gọi

    t.add_chunk("Chúng tôi muốn chốt giá trong tuần này ạ.", 30)
    assert a.analyze_once() == 0
    _, user2 = claude.calls[1]
    before, after = user2.split("ĐOẠN MỚI")
    assert "90 tỷ đồng" in before                      # đoạn cũ thành bối cảnh
    assert "chốt giá trong tuần này" in after and "90 tỷ đồng" not in after.split("CẢNH BÁO ĐÃ GỬI")[0]
    assert "- Họ nói LNST 90 tỷ ≠ hồ sơ 72 tỷ" in user2   # nhắc Claude đừng lặp lại
    log = (tmp_path / "canh_bao.log").read_text(encoding="utf-8")
    assert "ĐÃ GỬI" in log and "SAI_SO" in log


def test_claude_failure_does_not_lose_text(tmp_path):
    a, t, claude, notifier, logs = make(tmp_path, ClaudeError("hết hạn mức"), ALERT)
    t.add_chunk("Lợi nhuận sau thuế năm 2025 là 90 tỷ đồng.", 0)
    assert a.analyze_once() == -1
    assert any("hết hạn mức" in m for m in logs)
    assert a.analyze_once() == 1                        # lượt sau soi lại đúng đoạn đó
    assert "90 tỷ đồng" in claude.calls[1][1].split("ĐOẠN MỚI")[1]


def test_unparseable_reply_is_treated_as_no_alert(tmp_path):
    a, t, _, notifier, _ = make(tmp_path, "Tôi không thấy gì đáng nói.")
    t.add_chunk("Một đoạn trao đổi bình thường về lịch làm việc.", 0)
    assert a.analyze_once() == 0 and notifier.sent == []


def test_low_severity_logged_but_not_sent(tmp_path):
    a, t, _, notifier, _ = make(tmp_path, '{"alerts":[{"type":"GOI_Y","severity":1,"message":"Có thể nhắc thanh khoản thấp"}]}')
    t.add_chunk("Cổ phiếu của chúng tôi giao dịch khá ít ạ.", 0)
    assert a.analyze_once() == 0 and notifier.sent == []
    assert "KHÔNG GỬI (dưới mức tối thiểu)" in (tmp_path / "canh_bao.log").read_text(encoding="utf-8")


def test_batch_is_one_message_sorted_by_severity(tmp_path):
    reply = ('{"alerts":[{"type":"GOI_Y","severity":2,"message":"Nêu trung vị P/E 11,5x"},'
             '{"type":"CHAM_GIOI_HAN","severity":3,"message":"Giá 15x vượt trần 13x"}]}')
    a, t, _, notifier, _ = make(tmp_path, reply)
    t.add_chunk("Chúng tôi đề xuất giá phát hành tương đương 15 lần P/E.", 0)
    assert a.analyze_once() == 2
    assert notifier.sent == ["🛑 Giá 15x vượt trần 13x\n💬 Nêu trung vị P/E 11,5x"]


# ------------------------------------------------------------------ biên bản
def test_minutes_single_call(tmp_path):
    claude = FakeClaude("# Biên bản\n1. Tóm tắt ...")
    text = "[00:00] " + "nội dung họp " * 40
    md = build_minutes(claude, PROFILE, text, log=lambda m: None)
    assert md == "# Biên bản\n1. Tóm tắt ...\n"
    system, user = claude.calls[0]
    assert len(claude.calls) == 1
    for must in ("Tóm tắt", "cam kết", "CHƯA được bên mình phản hồi", "Việc cần làm tiếp", "email follow-up", "(?)"):
        assert must in system
    assert "LNST 2025: 72 tỷ đồng" in system and user.startswith("TRANSCRIPT:\n[00:00]")


def test_minutes_skipped_for_tiny_transcript():
    claude = FakeClaude()
    assert build_minutes(claude, PROFILE, "quá ngắn", log=lambda m: None) is None
    assert claude.calls == []


def test_minutes_splits_long_transcript_then_merges():
    lines = [f"[{i:02d}:00] dòng số {i} " + "x" * 80 for i in range(30)]
    text = "\n".join(lines)

    class ByPrompt(FakeClaude):
        def ask(self, system_prompt, user_text, timeout=None):
            self.calls.append((system_prompt, user_text))
            is_part = "MỘT PHẦN của transcript" in system_prompt
            return ClaudeResult(text=f"ghi chú {len(self.calls)}" if is_part else "BIÊN BẢN CUỐI", seconds=1.0)

    claude = ByPrompt()
    md = build_minutes(claude, PROFILE, text, max_chars=1000, log=lambda m: None)
    assert md == "BIÊN BẢN CUỐI\n"
    part_calls, final = claude.calls[:-1], claude.calls[-1]
    assert len(part_calls) >= 3
    assert all("MỘT PHẦN của transcript" in system for system, _ in part_calls)
    joined = "\n".join(user.split("\n", 1)[1] for _, user in part_calls)
    assert joined == text                                  # không mất dòng nào khi chia
    assert "ghi chú 1" in final[1] and "Tóm tắt (tối đa 6 dòng)" in final[0]


def test_split_transcript_boundaries():
    assert split_transcript("ngắn", 100) == ["ngắn"]
    parts = split_transcript("a" * 250, 100)               # một dòng dài bất thường
    assert [len(p) for p in parts] == [100, 100, 50]
    parts = split_transcript("\n".join(["dòng"] * 50), 30)
    assert all(len(p) <= 30 for p in parts) and "\n".join(parts) == "\n".join(["dòng"] * 50)


# ------------------------------------------------------------------ chế độ nhận xét (--notes)
def make_with_notes(tmp_path, *replies):
    transcript, claude, notifier, logs = Transcript(), FakeClaude(*replies), FakeNotifier(), []
    a = Analyzer(transcript, claude, PROFILE, AlertFilter(2, 60), AlertLog(tmp_path / "canh_bao.log"),
                 notifier, min_new_chars=20, log=logs.append, note_path=tmp_path / "nhan_xet.log")
    return a, transcript, claude, notifier, logs


def test_notes_mode_prints_and_saves_note_even_without_alerts(tmp_path):
    a, t, claude, notifier, logs = make_with_notes(
        tmp_path, '{"alerts":[],"note":"Đối tác trình bày mô hình BNPL, chưa nêu số liệu nào mâu thuẫn hồ sơ."}')
    t.add_chunk("Platform này kết nối người bán hàng với các công ty Buy Now Pay Later.", 0)
    assert a.analyze_once() == 0
    assert "CHẾ ĐỘ NHẬN XÉT" in claude.calls[0][0]                         # prompt có yêu cầu nhận xét
    assert any(m == "💭 Claude: Đối tác trình bày mô hình BNPL, chưa nêu số liệu nào mâu thuẫn hồ sơ." for m in logs)
    assert notifier.sent == []                                                # nhận xét KHÔNG gửi Telegram
    saved = (tmp_path / "nhan_xet.log").read_text(encoding="utf-8")
    assert "Đối tác trình bày mô hình BNPL" in saved


def test_notes_mode_alerts_still_sent_and_missing_note_is_reported(tmp_path):
    a, t, _, notifier, logs = make_with_notes(tmp_path, ALERT)               # Claude quên trường note
    t.add_chunk("Lợi nhuận sau thuế năm 2025 là 90 tỷ đồng.", 0)
    assert a.analyze_once() == 1 and notifier.sent == ["⚠️ Họ nói LNST 90 tỷ ≠ hồ sơ 72 tỷ"]
    assert any("không gửi nhận xét" in m for m in logs)


def test_default_mode_has_no_note_request_and_no_note_file(tmp_path):
    a, t, claude, _, logs = make(tmp_path, '{"alerts":[],"note":"bỏ qua"}')
    t.add_chunk("Một đoạn trao đổi bình thường về lịch làm việc.", 0)
    a.analyze_once()
    assert "CHẾ ĐỘ NHẬN XÉT" not in claude.calls[0][0]
    assert not any(m.startswith("💭") for m in logs)
    assert not (tmp_path / "nhan_xet.log").exists()


def test_program_notes_alone_do_not_trigger_a_claude_call(tmp_path):
    a, t, claude, _, _ = make(tmp_path, min_new_chars=20)
    t.add_note("Mất âm thanh 02:44–03:07 (23 giây, điện thoại tắt màn hình hoặc mic tạm dừng)", 164)
    assert a.analyze_once(min_new_chars=1) == -1 and claude.calls == []     # kể cả lượt soi nốt cuối họp
    t.add_chunk("Bên em vẫn giữ định giá pre-money 35 triệu đô như đã nói.", 190)
    assert a.analyze_once() == 0
    assert "Mất âm thanh" in claude.calls[0][1]                              # nhưng vẫn gửi kèm làm ngữ cảnh
