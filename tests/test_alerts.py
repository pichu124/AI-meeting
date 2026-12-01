"""Parse cảnh báo JSON và bộ lọc (mức độ / trùng / khoảng nghỉ)."""
from meeting_copilot.alerts import (DUPLICATE, HELD, LOW_SEVERITY, SENT, Alert, AlertFilter, AlertLog,
                                    parse_alerts)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def A(msg, sev=2, kind="SAI_SO"):
    return Alert(kind, sev, msg, "trích")


# ------------------------------------------------------------------ parse
def test_parse_clean_json():
    raw = '{"alerts":[{"type":"SAI_SO","severity":3,"message":"Họ nói LNST 90 tỷ ≠ hồ sơ 72 tỷ","quote":"lợi nhuận 90 tỷ"}]}'
    [a] = parse_alerts(raw)
    assert (a.type, a.severity, a.quote) == ("SAI_SO", 3, "lợi nhuận 90 tỷ")
    assert a.line == "⚠️ Họ nói LNST 90 tỷ ≠ hồ sơ 72 tỷ"


def test_parse_with_extra_text_and_code_fence():
    raw = 'Đây là kết quả:\n```json\n{"alerts":[{"type":"GOI_Y","severity":2,"message":"Nêu trung vị P/E 11,5x","quote":"ngành 15-18x"}]}\n```\nHết.'
    [a] = parse_alerts(raw)
    assert a.type == "GOI_Y" and a.message == "Nêu trung vị P/E 11,5x"


def test_parse_skips_unrelated_braces_before_json():
    raw = 'Ghi chú {không phải json} rồi mới tới {"alerts":[{"type":"THIEU_CAN_CU","severity":2,"message":"Hỏi lại căn cứ"}]}'
    [a] = parse_alerts(raw)
    assert a.type == "THIEU_CAN_CU" and a.quote == ""


def test_parse_empty_and_garbage():
    assert parse_alerts('{"alerts":[]}') == []
    assert parse_alerts("") == []
    assert parse_alerts("Không có gì đáng cảnh báo.") == []
    assert parse_alerts('{"alerts": "sai kiểu"}') == []
    assert parse_alerts('{"alerts":[{"type":"SAI_SO"') == []


def test_parse_normalizes_fields():
    raw = '{"alerts":[{"type":"sai_so","severity":"3","message":"  A   B  "},{"type":"LA","severity":9,"message":"x"},{"type":"GOI_Y","severity":null,"message":"y"},{"severity":2},"rác"]}'
    a, b, c = parse_alerts(raw)
    assert (a.type, a.severity, a.message) == ("SAI_SO", 3, "A B")
    assert (b.type, b.severity) == ("GOI_Y", 3)  # loại lạ → GOI_Y, mức kẹp về 1–3
    assert c.severity == 1


def test_parse_truncates_long_message_to_20_words():
    msg = " ".join(f"chữ{i}" for i in range(40))
    [a] = parse_alerts('{"alerts":[{"type":"SAI_SO","severity":2,"message":"%s"}]}' % msg)
    assert len(a.message.rstrip("…").split()) == 20 and a.message.endswith("…")


# ------------------------------------------------------------------ lọc
def test_filter_min_severity():
    f = AlertFilter(min_severity=2, cooldown_sec=60, clock=Clock())
    out = f.process_batch([A("chỉ ghi nhận", 1), A("nên phản hồi", 2)])
    assert [d for _, d in out] == [LOW_SEVERITY, SENT]


def test_filter_blocks_exact_and_near_duplicates():
    clock = Clock()
    f = AlertFilter(min_severity=2, cooldown_sec=0, clock=clock)
    assert f.process_batch([A("Họ nói P/E ngành 15-18x ≠ hồ sơ 11,5x")])[0][1] == SENT
    clock.t += 300
    out = f.process_batch([
        A("Họ nói P/E ngành 15-18x ≠ hồ sơ 11,5x"),      # y hệt
        A("họ nói P/E ngành 15–18x ≠ hồ sơ 11,5x!"),      # khác dấu câu / hoa thường
        A("Họ nói P/E ngành 15-18x khác hồ sơ 11,5x"),    # gần giống
        A("Hỏi lại: căn cứ lợi nhuận gấp đôi?"),          # khác hẳn
    ])
    assert [d for _, d in out] == [DUPLICATE, DUPLICATE, DUPLICATE, SENT]


def test_filter_duplicate_within_same_batch():
    f = AlertFilter(clock=Clock())
    out = f.process_batch([A("Giá vượt trần 13x"), A("Giá vượt trần 13x")])
    assert [d for _, d in out] == [SENT, DUPLICATE]


def test_filter_cooldown_holds_then_releases():
    clock = Clock()
    f = AlertFilter(min_severity=2, cooldown_sec=60, clock=clock)
    assert f.process_batch([A("Họ nói doanh thu 1.200 tỷ ≠ hồ sơ 980 tỷ")])[0][1] == SENT
    clock.t += 30
    assert f.process_batch([A("Hỏi lại: căn cứ lợi nhuận gấp đôi?")])[0][1] == HELD
    assert f.release_due() == []                      # chưa hết khoảng nghỉ
    clock.t += 31
    assert [a.message for a in f.release_due()] == ["Hỏi lại: căn cứ lợi nhuận gấp đôi?"]   # gửi bù, không mất
    assert f.release_due() == []
    clock.t += 10
    assert f.process_batch([A("Lock-up 6 tháng chạm giới hạn 12 tháng")])[0][1] == HELD   # lần gửi bù cũng tính khoảng nghỉ


def test_filter_severity_3_always_sent_during_cooldown():
    clock = Clock()
    f = AlertFilter(min_severity=2, cooldown_sec=60, clock=clock)
    f.process_batch([A("Họ nói doanh thu 1.200 tỷ ≠ hồ sơ 980 tỷ")])
    clock.t += 5
    out = f.process_batch([A("Hỏi lại: căn cứ lợi nhuận gấp đôi?", 2), A("Giá 15x vượt trần 13x", 3, "CHAM_GIOI_HAN")])
    assert [d for _, d in out] == [HELD, SENT]


def test_filter_same_batch_shares_one_push():
    f = AlertFilter(min_severity=2, cooldown_sec=60, clock=Clock())
    out = f.process_batch([A("điểm thứ nhất"), A("điểm thứ hai hoàn toàn khác")])
    assert [d for _, d in out] == [SENT, SENT]


def test_filter_history_feeds_back_to_claude():
    f = AlertFilter(min_severity=3, clock=Clock())
    f.process_batch([A("mức thấp cũng phải nhớ", 1), A("mức ba", 3)])
    assert f.history == ["mức thấp cũng phải nhớ", "mức ba"]


def test_force_release_at_end_of_meeting():
    clock = Clock()
    f = AlertFilter(cooldown_sec=600, clock=clock)
    f.process_batch([A("Họ nói doanh thu 1.200 tỷ ≠ hồ sơ 980 tỷ")])
    f.process_batch([A("Hỏi lại: căn cứ lợi nhuận gấp đôi?")])
    assert [a.message for a in f.release_due(force=True)] == ["Hỏi lại: căn cứ lợi nhuận gấp đôi?"]


# ------------------------------------------------------------------ log
def test_log_records_every_alert_including_unsent(tmp_path):
    log = AlertLog(tmp_path / "canh_bao.log")
    log.write(A("đã gửi", 3), SENT)
    log.write(A("mức thấp", 1), LOW_SEVERITY)
    log.write(A("trùng"), DUPLICATE)
    log.write(A("giữ"), HELD)
    lines = (tmp_path / "canh_bao.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4
    assert "ĐÃ GỬI" in lines[0] and "mức 3" in lines[0] and "trích: trích" in lines[0]
    assert "KHÔNG GỬI (dưới mức tối thiểu)" in lines[1]
    assert "KHÔNG GỬI (trùng)" in lines[2]
    assert "CHƯA GỬI" in lines[3]


def test_parse_analysis_returns_note():
    from meeting_copilot.alerts import parse_analysis
    alerts, note = parse_analysis('Kết quả: {"alerts":[{"type":"GOI_Y","severity":2,"message":"Nêu P/E 11,5x"}],'
                                  '"note":"  Đối tác nêu   định giá ngành. "}')
    assert [a.message for a in alerts] == ["Nêu P/E 11,5x"] and note == "Đối tác nêu định giá ngành."
    assert parse_analysis('{"alerts":[]}') == ([], "")
    assert parse_analysis('{"alerts":[],"note":123}') == ([], "")
    assert parse_analysis("không phải json") == ([], "")
    assert len(parse_analysis('{"alerts":[],"note":"%s"}' % ("x" * 1000))[1]) == 400
