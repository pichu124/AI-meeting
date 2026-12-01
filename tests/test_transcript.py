"""Ghép transcript: bỏ phần trùng do chồng lấn, gom lượt nói, lưu file."""
from meeting_copilot.stt import Segment
from meeting_copilot.transcript import Transcript, fmt_time, last_sentences, merge_overlap


def test_merge_removes_repeated_words_at_boundary():
    prev = "Doanh thu năm ngoái đạt 980 tỷ đồng và lợi nhuận sau thuế"
    new = "lợi nhuận sau thuế là 72 tỷ đồng."
    assert merge_overlap(prev, new) == "là 72 tỷ đồng."


def test_merge_ignores_case_and_punctuation():
    prev = "chúng tôi đề xuất P/E 15 lần."
    new = "P/E 15 lần, vì ngành đang tăng trưởng"
    assert merge_overlap(prev, new) == "vì ngành đang tăng trưởng"


def test_merge_tolerates_garbled_word_at_boundary():
    # Máy chép lời hay cắt cụt chữ đầu đoạn mới ("uế" thay vì "thuế") hoặc thừa 1 chữ cuối đoạn cũ.
    prev = "kế hoạch tăng trưởng 12 phần trăm trong năm tới ạ"
    new = "ưởng 12 phần trăm trong năm tới dựa trên hợp đồng đã ký"
    assert merge_overlap(prev, new) == "dựa trên hợp đồng đã ký"


def test_merge_keeps_text_when_no_overlap():
    prev = "Chúng ta bắt đầu nhé."
    new = "Vâng, tôi xin trình bày phương án phát hành."
    assert merge_overlap(prev, new) == new


def test_merge_single_word_only_at_exact_boundary():
    assert merge_overlap("tổng cộng là 980 tỷ", "tỷ đồng doanh thu") == "đồng doanh thu"
    # "là" xuất hiện lệch ranh giới → không coi là trùng
    assert merge_overlap("giá trị là rất cao", "vậy là chúng ta thống nhất") == "vậy là chúng ta thống nhất"


def test_merge_keeps_speaker_label():
    prev = "[Người A] chúng tôi muốn giá cao hơn thị trường"
    new = "[Người A] cao hơn thị trường khoảng 10%\n[Người B] Tôi chưa đồng ý."
    out = merge_overlap(prev, new)
    assert out.startswith("[Người A] khoảng 10%")
    assert "[Người B] Tôi chưa đồng ý." in out


def test_merge_fully_duplicated_chunk_becomes_empty():
    assert merge_overlap("xin cảm ơn anh chị", "cảm ơn anh chị.") == ""


def test_merge_empty_inputs():
    assert merge_overlap("", "  xin chào ") == "xin chào"
    assert merge_overlap("xin chào", "   ") == ""


def test_add_chunk_dedupes_and_timestamps():
    t = Transcript()
    assert t.add_chunk("Doanh thu đạt 980 tỷ đồng", 0.0) == "[00:00] Doanh thu đạt 980 tỷ đồng"
    assert t.add_chunk("980 tỷ đồng, tăng 12% so với năm trước", 28.5) == "[00:28] tăng 12% so với năm trước"
    assert t.add_chunk("", 58.5) == ""
    assert t.full_text() == "[00:00] Doanh thu đạt 980 tỷ đồng\n[00:28] tăng 12% so với năm trước"


def test_full_text_only_grows_by_appending():
    # Bộ phân tích nhớ vị trí đã soi theo số ký tự → phần đầu transcript không được đổi.
    t = Transcript()
    t.add_segment(Segment("Xin chào", speaker="1", start_sec=0.2))
    before = t.full_text()
    t.add_segment(Segment(" các anh chị.", speaker="1", start_sec=1.0))
    t.add_segment(Segment("Chào anh.", speaker="2", start_sec=3.0))
    t.add_chunk("Đoạn tiếp theo", 30)
    assert t.full_text().startswith(before)


def test_add_turn_groups_by_speaker():
    t = Transcript()
    t.add_segment(Segment("Xin chào", speaker="1", start_sec=0.2))
    t.add_segment(Segment(" các anh chị.", speaker="1", start_sec=1.0))
    t.add_segment(Segment(" Chào anh.", speaker="2", start_sec=3.0))
    assert t.full_text() == "[00:00] [Người 1] Xin chào các anh chị.\n[00:03] [Người 2] Chào anh."


def test_save_writes_utf8_file(tmp_path):
    path = tmp_path / "transcript.txt"
    t = Transcript(path)
    t.add_chunk("Phát hành riêng lẻ 20 triệu cổ phiếu", 0)
    t.save()
    assert path.read_text(encoding="utf-8") == "[00:00] Phát hành riêng lẻ 20 triệu cổ phiếu\n"
    assert not (tmp_path / "transcript.txt.tmp").exists()


def test_last_sentences():
    text = "Câu một. Câu hai rất dài? Câu ba cuối cùng"
    assert last_sentences(text, n=2) == "Câu hai rất dài? Câu ba cuối cùng"
    assert last_sentences("", n=2) == ""
    assert len(last_sentences("a " * 1000, n=2, max_chars=50)) <= 50


def test_fmt_time():
    assert fmt_time(0) == "00:00"
    assert fmt_time(75.9) == "01:15"
    assert fmt_time(3723) == "1:02:03"
    assert fmt_time(None) == "--:--"


def test_merge_ignores_speaker_labels_when_matching():
    # Đoạn trước kết thúc giữa lượt nói của Người A; đoạn sau chép lại phần chồng lấn kèm nhãn.
    prev = "[Người B] đề xuất giá tương đương 15 lần P/E năm 2026.\n[Người A] Tôi ghi"
    new = "[Người B] năm 2026.\n[Người A] Tôi ghi nhận. Vậy kế hoạch tăng trưởng là bao nhiêu?\n[Người B] Dạ, 12%."
    assert merge_overlap(prev, new) == "[Người A] nhận. Vậy kế hoạch tăng trưởng là bao nhiêu?\n[Người B] Dạ, 12%."


def test_merge_does_not_treat_other_brackets_as_labels():
    prev = "con số này là [không rõ] tỷ đồng"
    new = "[không rõ] tỷ đồng theo báo cáo kiểm toán"
    assert merge_overlap(prev, new) == "theo báo cáo kiểm toán"


def test_merge_label_only_remainder_is_empty():
    assert merge_overlap("[Người A] xin cảm ơn anh chị", "[Người A] cảm ơn anh chị.\n[Người B]") == ""
