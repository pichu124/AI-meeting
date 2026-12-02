"""Interface chép lời: cắt đoạn, chồng lấn, backoff 429, giữ đoạn khi mất mạng."""
import io
import wave

import pytest

from conftest import FakeTranscriber, silence, tone
from meeting_copilot.audio import BYTES_PER_SEC
from meeting_copilot.stt import FatalError, RateLimitError, Segment, Transcriber, TransientError


def run(t: Transcriber, pcm: bytes, timeout=10):
    out: list[Segment] = []
    t.start(out.append)
    for i in range(0, len(pcm), 3200):
        t.feed(pcm[i: i + 3200])
    left = t.finish(timeout=timeout)
    return out, left


def test_chunks_are_cut_with_overlap_and_emitted_in_order():
    t = FakeTranscriber(chunk_sec=2, overlap_sec=0.5)
    segs, left = run(t, tone(5))
    assert left == []
    assert [s.text for s in segs] == ["đoạn 0", "đoạn 1", "đoạn 2"]
    assert [s.chunk_index for s in segs] == [0, 1, 2]
    # Đoạn sau bắt đầu sớm 0,5 giây (phần chồng lấn); đoạn cuối là phần dư 1 giây.
    assert [round(s.start_sec, 2) for s in segs] == [0.0, 1.5, 3.5]
    assert [(round(st.start_sec, 2), round(st.end_sec, 2)) for st in t.stats] == [(0.0, 2.0), (1.5, 4.0), (3.5, 5.0)]


def test_overlap_audio_is_really_included():
    seen = []

    class Rec(FakeTranscriber):
        def transcribe_chunk(self, chunk, prev_text):
            seen.append(chunk)
            return "x"

    pcm = tone(4)
    run(Rec(chunk_sec=2, overlap_sec=0.5), pcm)
    assert len(seen[0].pcm) == 2 * BYTES_PER_SEC
    assert len(seen[1].pcm) == int(2.5 * BYTES_PER_SEC)
    assert seen[1].pcm[: BYTES_PER_SEC // 2] == seen[0].pcm[-BYTES_PER_SEC // 2:]
    with wave.open(io.BytesIO(seen[1].wav())) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        assert w.getnframes() == int(2.5 * 16000)


def test_previous_text_is_passed_as_context():
    t = FakeTranscriber(script=["câu một", "câu hai"], chunk_sec=2, overlap_sec=0)
    run(t, tone(4))
    assert t.calls == [(0, ""), (1, "câu một")]


def test_tiny_tail_is_dropped_but_half_second_is_kept():
    t = FakeTranscriber(chunk_sec=2, overlap_sec=0)
    segs, _ = run(t, tone(2.2))
    assert len(segs) == 1
    t = FakeTranscriber(chunk_sec=2, overlap_sec=0)
    segs, _ = run(t, tone(2.6))
    assert len(segs) == 2


def test_rate_limit_backs_off_using_retry_after():
    t = FakeTranscriber(script=[RateLimitError("429", retry_after=7), RateLimitError("429"), "ok"],
                        chunk_sec=2, overlap_sec=0)
    segs, left = run(t, tone(2))
    assert [s.text for s in segs] == ["ok"] and left == []
    assert t.waits == [7, 4.0]           # lần 1 theo retry-after; lần 2 theo backoff tăng dần
    assert t.stats[0].attempts == 3
    assert any("429" in m for m in t.logs)


def test_network_loss_keeps_chunk_and_retries_until_success():
    t = FakeTranscriber(script=[TransientError("ConnectError")] * 4 + ["chép được rồi", "đoạn sau"],
                        chunk_sec=2, overlap_sec=0, max_backoff=5)
    segs, left = run(t, tone(4))
    assert [s.text for s in segs] == ["chép được rồi", "đoạn sau"]   # không mất đoạn, đúng thứ tự
    assert left == []
    assert t.waits == [2.0, 4.0, 5, 5]                               # backoff có trần
    assert sum("lỗi kết nối" in m for m in t.logs) == 1               # chỉ báo một lần, không spam
    assert any("có mạng lại" in m for m in t.logs)


def test_unknown_exception_does_not_crash_worker():
    t = FakeTranscriber(script=[ValueError("lạ"), "ổn"], chunk_sec=2, overlap_sec=0)
    segs, _ = run(t, tone(2))
    assert [s.text for s in segs] == ["ổn"]


def test_still_offline_at_finish_returns_unfinished_chunks():
    class Offline(FakeTranscriber):
        def transcribe_chunk(self, chunk, prev_text):
            raise TransientError("mất mạng")

    t = Offline(chunk_sec=2, overlap_sec=0, wait=None)   # chờ thật bằng Event để finish() ngắt được
    out, left = run(t, tone(6), timeout=0.3)
    assert out == []
    assert [c.index for c in left] == [0, 1, 2]          # cả 3 đoạn được giữ lại để lưu
    assert all(st.status == "failed" for st in t.stats)
    assert len(left[0].wav()) > 2 * BYTES_PER_SEC


def test_fatal_error_stops_calling_and_keeps_remaining_chunks():
    t = FakeTranscriber(script=[FatalError("Sai khóa API")], chunk_sec=2, overlap_sec=0)
    out, left = run(t, tone(6))
    assert out == [] and [c.index for c in left] == [0, 1, 2]
    assert len(t.calls) == 1                              # không gọi lại vô ích
    assert t.error == "Sai khóa API"


def test_silent_chunks_are_skipped_without_calling_service():
    t = FakeTranscriber(chunk_sec=2, overlap_sec=0)
    segs, left = run(t, silence(4) + tone(2))
    assert [c[0] for c in t.calls] == [2]
    assert [st.status for st in t.stats] == ["silent", "silent", "ok"]
    assert left == []
    assert any("im lặng" in m for m in t.logs)


def test_silence_check_can_be_disabled():
    t = FakeTranscriber(chunk_sec=2, overlap_sec=0, silence_rms=0)
    run(t, silence(2))
    assert len(t.calls) == 1


def test_empty_result_emits_nothing():
    t = FakeTranscriber(script=["   ", "có chữ"], chunk_sec=2, overlap_sec=0)
    segs, _ = run(t, tone(4))
    assert [s.text for s in segs] == ["có chữ"]


def test_cannot_instantiate_incomplete_transcriber():
    class Half(Transcriber):
        def start(self, on_segment):
            pass

    with pytest.raises(TypeError):
        Half()


def test_exhausted_daily_quota_stops_retrying_and_keeps_audio():
    # Google báo "retry in 3h6m25s": chờ trong cuộc họp là vô ích → dừng gọi, giữ âm thanh để chép sau.
    t = FakeTranscriber(script=[RateLimitError("limit: 20 requests per day", retry_after=11185)],
                        chunk_sec=2, overlap_sec=0)
    out, left = run(t, tone(6))
    assert out == [] and [c.index for c in left] == [0, 1, 2]
    assert len(t.calls) == 1 and t.waits == []
    assert "hết hạn mức" in t.error and "3 giờ 6 phút" in t.error and "--stt" in t.error


def test_short_rate_limit_wait_is_still_retried():
    t = FakeTranscriber(script=[RateLimitError("limit", retry_after=45), "ok"], chunk_sec=2, overlap_sec=0)
    out, left = run(t, tone(2))
    assert [s.text for s in out] == ["ok"] and t.waits == [45] and t.error is None


def test_silence_warning_can_be_turned_off_for_phone_mode():
    t = FakeTranscriber(chunk_sec=2, overlap_sec=0)
    t.warn_on_silence = False
    run(t, silence(4))
    assert not any("im lặng" in m for m in t.logs)
