"""Groq / Gemini / Soniox với mock — không gọi dịch vụ thật."""
import asyncio
import base64
import json
import threading
import time

import httpx
import pytest

from conftest import tone
from meeting_copilot.stt import FatalError, RateLimitError, Segment, TransientError
from meeting_copilot.stt.base import AudioChunk
from meeting_copilot.stt.gemini import GeminiTranscriber, is_transcribe_model
from meeting_copilot.stt.groq import GROQ_URL, GroqTranscriber
from meeting_copilot.stt.soniox import SonioxTranscriber

TERMS = ["Công ty ABC", "phát hành riêng lẻ", "EV/EBITDA"]


def chunk(seconds=1.0, index=0):
    return AudioChunk(index, 0.0, seconds, tone(seconds))


# =============================================================== Groq
def groq_with(handler, **kw):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return GroqTranscriber("gsk_test", terms=TERMS, client=client, **kw)


def test_groq_request_has_model_language_prompt_and_wav():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = request.content
        return httpx.Response(200, json={"text": " Doanh thu 980 tỷ đồng. "})

    t = groq_with(handler)
    assert t.transcribe_chunk(chunk(), "") == "Doanh thu 980 tỷ đồng."
    assert seen["url"] == GROQ_URL and seen["auth"] == "Bearer gsk_test"
    body = seen["body"]
    assert b'name="model"\r\n\r\nwhisper-large-v3\r\n' in body
    assert b'name="language"\r\n\r\nvi\r\n' in body
    assert b'name="response_format"\r\n\r\nverbose_json\r\n' in body
    assert "Công ty ABC, phát hành riêng lẻ, EV/EBITDA".encode() in body
    assert b'filename="chunk_0000.wav"' in body and b"RIFF" in body


def test_groq_model_can_be_switched_to_turbo():
    def handler(request):
        assert b"whisper-large-v3-turbo" in request.content
        return httpx.Response(200, json={"text": "ok"})

    assert groq_with(handler, model="whisper-large-v3-turbo").transcribe_chunk(chunk(), "") == "ok"


def test_groq_429_maps_to_rate_limit_with_retry_after():
    t = groq_with(lambda r: httpx.Response(429, headers={"retry-after": "12"},
                                           json={"error": {"message": "Rate limit reached"}}))
    with pytest.raises(RateLimitError) as e:
        t.transcribe_chunk(chunk(), "")
    assert e.value.retry_after == 12.0


def test_groq_network_and_server_errors_are_transient():
    def boom(request):
        raise httpx.ConnectError("mất mạng")

    with pytest.raises(TransientError):
        groq_with(boom).transcribe_chunk(chunk(), "")
    with pytest.raises(TransientError):
        groq_with(lambda r: httpx.Response(503, text="busy")).transcribe_chunk(chunk(), "")


def test_groq_bad_key_is_fatal_and_missing_key_is_reported():
    t = groq_with(lambda r: httpx.Response(401, json={"error": {"message": "Invalid API Key"}}))
    with pytest.raises(FatalError, match="Invalid API Key"):
        t.transcribe_chunk(chunk(), "")
    with pytest.raises(FatalError, match="GROQ_API_KEY"):
        GroqTranscriber("", terms=TERMS)


def test_groq_drops_hallucinated_segments_and_prompt_echo():
    body = {"text": "bỏ", "segments": [
        {"text": " Xin chào các anh chị.", "no_speech_prob": 0.01, "avg_logprob": -0.2},
        {"text": " Hãy đăng ký kênh.", "no_speech_prob": 0.92, "avg_logprob": -1.4},
    ]}
    assert groq_with(lambda r: httpx.Response(200, json=body)).transcribe_chunk(chunk(), "") == "Xin chào các anh chị."
    echo = {"text": "Công ty ABC, phát hành riêng lẻ"}
    assert groq_with(lambda r: httpx.Response(200, json=echo)).transcribe_chunk(chunk(), "") == ""


@pytest.mark.parametrize("text", [
    "Các bạn có thể nhớ đăng ký kênh để ủng hộ kênh của mình nhé.",   # gặp thật trên ghi âm họp
    "Hãy subscribe cho kênh Ghiền Mì Gõ để không bỏ lỡ những video hấp dẫn",
    "ĐĐCĐ và các bạn nhé.",                                          # gặp thật: thuật ngữ + lời chào
    "ĐHĐCĐ",                                                         # gặp thật: một thuật ngữ đứng một mình
    "EV/EBITDA.",
    "Cảm ơn các bạn đã theo dõi.",
    # gặp thật qua chế độ điện thoại: câu mở đầu kiểu YouTube chen vào đầu đoạn
    "Các bạn có thể nhận thêm thông tin về các cơ sở thông tin của mình trong phần bình luận.",
])
def test_groq_drops_typical_whisper_hallucinations(text):
    t = GroqTranscriber("k", terms=TERMS + ["ĐHĐCĐ"],
                        client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"text": text}))))
    assert t.transcribe_chunk(chunk(), "") == ""


@pytest.mark.parametrize("text", [
    "pre-money valuation của bên này là 35 triệu đúng không anh?",
    "Lock-up 6 tháng thôi.",                       # câu ngắn có thuật ngữ nhưng là lời nói thật
    "Phát hành riêng lẻ cho Công ty ABC",
    "Vâng, em gửi lại cho các bạn nhé, cụ thể là bản term sheet sửa đổi hôm qua.",
    "ĐHĐCĐ thường niên năm nay đã thông qua kế hoạch tăng vốn",
])
def test_groq_keeps_real_speech(text):
    t = GroqTranscriber("k", terms=TERMS + ["ĐHĐCĐ", "lock-up"],
                        client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"text": text}))))
    assert t.transcribe_chunk(chunk(), "") == text


def test_groq_marks_garbled_segments_as_unclear():
    # Gặp thật khi gửi đoạn 5 phút cho Groq: chữ có dấu bị rơi mất.
    body = {"text": "", "segments": [
        {"text": " B c th nh th b scan tr data room v c b c th t ra", "no_speech_prob": 0.1, "avg_logprob": -0.4},
        {"text": " C trong tr h g v th c v s d l g", "no_speech_prob": 0.1, "avg_logprob": -0.4},
        {"text": " Thì nếu mà dùng DCF thì nó sẽ rơi vào tầm khoảng 35 triệu", "no_speech_prob": 0.05, "avg_logprob": -0.2},
    ]}
    t = groq_with(lambda r: httpx.Response(200, json=body))
    assert t.transcribe_chunk(chunk(), "") == "[không rõ] Thì nếu mà dùng DCF thì nó sẽ rơi vào tầm khoảng 35 triệu"


@pytest.mark.parametrize("text", [
    "EV/EBITDA 7,8x so với P/E 11,5x của nhóm so sánh",
    "Ok, BNPL và consumer finance ở VN đều cần eKYC",
    "Q3 và Q4 năm 2026 doanh thu tăng 12% đó anh",
])
def test_groq_short_codes_and_abbreviations_are_not_garbled(text):
    from meeting_copilot.stt.groq import _is_garbled
    assert not _is_garbled(text)


def test_groq_drops_only_the_hallucinated_segment_in_a_chunk():
    body = {"text": "", "segments": [
        {"text": " Các bạn có thể nhớ đăng ký kênh để ủng hộ kênh của mình nhé.", "no_speech_prob": 0.1, "avg_logprob": -0.3},
        {"text": " nếu mà mình gọi được vốn thì", "no_speech_prob": 0.05, "avg_logprob": -0.2},
    ]}
    t = groq_with(lambda r: httpx.Response(200, json=body))
    assert t.transcribe_chunk(chunk(), "") == "nếu mà mình gọi được vốn thì"


def test_groq_prompt_is_truncated_top_down_with_warning():
    terms = [f"thuật ngữ quan trọng số {i}" for i in range(80)]
    t = GroqTranscriber("k", terms=terms, client=httpx.Client(transport=httpx.MockTransport(lambda r: None)))
    assert t.budget.truncated and t.prompt.startswith("thuật ngữ quan trọng số 0, thuật ngữ quan trọng số 1")
    assert terms[-1] not in t.prompt and "224" in t.budget.warning()


def test_groq_end_to_end_through_chunker_with_429_then_success():
    replies = iter([httpx.Response(429, headers={"retry-after": "3"}, json={"error": {"message": "limit"}}),
                    httpx.Response(200, json={"text": "đoạn một"}),
                    httpx.Response(200, json={"text": "đoạn hai"})])
    waits, out = [], []
    t = groq_with(lambda r: next(replies), chunk_sec=2, overlap_sec=0.5, wait=waits.append, log=lambda m: None)
    t.start(out.append)
    t.feed(tone(4))
    assert t.finish(timeout=10) == []
    assert [s.text for s in out] == ["đoạn một", "đoạn hai"] and waits == [3.0]


# =============================================================== Gemini
class FakeInteractions:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def create(self, **kw):
        self.requests.append(kw)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return type("Resp", (), {"output_text": r})()


class FakeGenai:
    def __init__(self, *replies):
        self.interactions = FakeInteractions(replies)


class ApiError(Exception):
    def __init__(self, status, msg="lỗi"):
        super().__init__(msg)
        self.status_code = status


def test_gemini_model_kind_detection():
    assert is_transcribe_model("gemini-3.5-transcribe")
    assert not is_transcribe_model("gemini-3.8-flash")


def test_gemini_transcribe_uses_vocabulary_without_diarization():
    client = FakeGenai("Doanh thu 980 tỷ")
    t = GeminiTranscriber("", "gemini-3.5-transcribe", TERMS, client=client)
    assert t.transcribe_chunk(chunk(), "câu trước") == "Doanh thu 980 tỷ"
    [req] = client.interactions.requests
    assert req["model"] == "gemini-3.5-transcribe"
    assert req["store"] is False                                  # không cho Google lưu phiên
    tcfg = req["generation_config"]["transcription_config"]
    assert tcfg["custom_vocabulary"] == TERMS
    assert tcfg["language_codes"] == ["vi-VN", "en-US"]
    assert "mode" not in tcfg and "diarization" not in json.dumps(req)   # KHÔNG bật tách người nói
    assert "system_instruction" not in req
    [audio] = req["input"]
    assert audio["type"] == "audio" and audio["mime_type"] == "audio/wav"
    assert base64.b64decode(audio["data"])[:4] == b"RIFF"         # gửi inline, không upload file


def test_gemini_transcribe_caps_vocabulary_at_1000_and_omits_when_empty():
    many = [f"t{i}" for i in range(1500)]
    t = GeminiTranscriber("", "gemini-3.5-transcribe", many, client=FakeGenai())
    assert len(t.build_request(chunk(), "")["generation_config"]["transcription_config"]["custom_vocabulary"]) == 1000
    t = GeminiTranscriber("", "gemini-3.5-transcribe", [], client=FakeGenai())
    assert "custom_vocabulary" not in t.build_request(chunk(), "")["generation_config"]["transcription_config"]


def test_gemini_flash_uses_prompt_with_terms_labels_and_previous_context():
    client = FakeGenai("[Người A] Giá 15 lần.\n[Người B] [không rõ]")
    t = GeminiTranscriber("", "gemini-3.8-flash", TERMS, client=client)
    prev = "Câu rất cũ. Chúng tôi đề xuất P/E 15 lần. Anh thấy sao?"
    assert t.transcribe_chunk(chunk(), prev) == "[Người A] Giá 15 lần.\n[Người B] [không rõ]"
    [req] = client.interactions.requests
    assert req["model"] == "gemini-3.8-flash" and req["store"] is False
    system = req["system_instruction"]
    for must in ("NGUYÊN VĂN", "chữ số", "[Người A]", "[không rõ]", "Công ty ABC, phát hành riêng lẻ, EV/EBITDA"):
        assert must in system
    text_part, audio = req["input"]
    assert "Chúng tôi đề xuất P/E 15 lần. Anh thấy sao?" in text_part["text"]   # 2 câu cuối đoạn trước
    assert "Câu rất cũ" not in text_part["text"]
    assert audio["type"] == "audio"
    assert "transcription_config" not in req["generation_config"]


def test_gemini_flash_collapses_blank_lines_between_turns():
    client = FakeGenai("[Người A] Chào anh.\n\n[Người B] Vâng.\n \n\n[Người A] Mời chị.")
    t = GeminiTranscriber("", "gemini-3.8-flash", TERMS, client=client)
    assert t.transcribe_chunk(chunk(), "") == "[Người A] Chào anh.\n[Người B] Vâng.\n[Người A] Mời chị."


def test_gemini_overloaded_model_is_transient_with_clear_reason():
    err = ApiError(503, "gemini-3.8-flash is currently experiencing high demand")
    t = GeminiTranscriber("", "gemini-3.8-flash", TERMS, client=FakeGenai(err))
    with pytest.raises(TransientError, match="quá tải"):
        t.transcribe_chunk(chunk(), "")


def test_gemini_flash_first_chunk_and_fence_cleanup():
    client = FakeGenai("```\nXin chào\n```", "(không có lời nói)")
    t = GeminiTranscriber("", "gemini-3.8-flash", TERMS, client=client)
    assert t.transcribe_chunk(chunk(), "") == "Xin chào"
    assert "đầu cuộc họp" in client.interactions.requests[0]["input"][0]["text"]
    assert t.transcribe_chunk(chunk(), "") == ""


def test_gemini_error_mapping():
    t = GeminiTranscriber("", "gemini-3.8-flash", TERMS,
                          client=FakeGenai(ApiError(429, "Quota exceeded. Please retry in 21.5s."),
                                           ApiError(503), ConnectionError("mất mạng"), ApiError(403, "API key not valid")))
    with pytest.raises(RateLimitError) as e:
        t.transcribe_chunk(chunk(), "")
    assert e.value.retry_after == 21.5
    with pytest.raises(TransientError):
        t.transcribe_chunk(chunk(), "")
    with pytest.raises(TransientError):
        t.transcribe_chunk(chunk(), "")
    with pytest.raises(FatalError, match="API key not valid"):
        t.transcribe_chunk(chunk(), "")


def test_gemini_reads_long_retry_hint_for_daily_quota():
    from meeting_copilot.stt.gemini import _retry_delay
    msg = ("Rate limit exceeded for model gemini-3.8-flash (limit: 20 requests per day on Free Tier). "
           "Please retry in 3h6m25s or upgrade your tier")
    assert _retry_delay(msg) == 3 * 3600 + 6 * 60 + 25
    assert _retry_delay("Please retry in 21.5s.") == 21.5
    assert _retry_delay("retryDelay: 30s") == 30
    assert _retry_delay("Quota exceeded") is None
    t = GeminiTranscriber("", "gemini-3.8-flash", TERMS, client=FakeGenai(ApiError(429, msg)))
    with pytest.raises(RateLimitError) as e:
        t.transcribe_chunk(chunk(), "")
    assert e.value.retry_after == 11185


def test_gemini_incomplete_response_is_retried_not_accepted_as_empty():
    class Incomplete:
        output_text = ""
        status = "incomplete"

    client = FakeGenai()
    client.interactions.create = lambda **kw: Incomplete()
    t = GeminiTranscriber("", "gemini-3.8-flash", TERMS, client=client)
    with pytest.raises(TransientError, match="chưa hoàn tất"):
        t.transcribe_chunk(chunk(), "")


def test_gemini_flash_prompt_asks_for_full_transcription_of_overlap():
    t = GeminiTranscriber("", "gemini-3.8-flash", TERMS, client=FakeGenai())
    system = t.build_request(chunk(), "")["system_instruction"]
    assert "ĐẦY ĐỦ" in system and "tự bỏ phần trùng" in system


def test_gemini_requires_model_and_key():
    with pytest.raises(FatalError, match="GEMINI_STT_MODEL"):
        GeminiTranscriber("key", "", TERMS)
    with pytest.raises(FatalError, match="GEMINI_API_KEY"):
        GeminiTranscriber("", "gemini-3.8-flash", TERMS)


# =============================================================== Soniox (server WebSocket giả)
class FakeSoniox:
    """Server giả theo giao thức Soniox: nhận config, nhận âm thanh, khung text rỗng → `finished`."""

    def __init__(self, drop_first_connection=False, reject_auth=False):
        self.drop_first = drop_first_connection
        self.reject_auth = reject_auth
        self.connections = 0
        self.auth_headers, self.configs, self.audio_bytes, self.texts = [], [], [], []
        self.ready = threading.Event()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._serve()), daemon=True)

    def __enter__(self):
        self._thread.start()
        assert self.ready.wait(5)
        return self

    def __exit__(self, *exc):
        self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(5)

    async def _serve(self):
        import websockets
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        async with websockets.serve(self._handler, "127.0.0.1", 0) as server:
            self.url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            self.ready.set()
            await self._stop.wait()

    async def _handler(self, ws):
        self.connections += 1
        n = self.connections
        self.auth_headers.append(ws.request.headers.get("Authorization"))
        self.configs.append(json.loads(await ws.recv()))
        if self.reject_auth:
            await ws.send(json.dumps({"error_code": 401, "error_message": "Invalid API key"}))
            return
        received = 0
        async for msg in ws:
            if isinstance(msg, bytes):
                received += len(msg)
                if self.drop_first and n == 1 and received >= 6400:
                    await ws.close(code=1011)     # giả lập rớt mạng giữa chừng
                    return
                continue
            if msg != "":
                self.texts.append(json.loads(msg))   # ping / keepalive
                continue
            if msg == "":                          # khung text rỗng = kết thúc luồng
                self.audio_bytes.append(received)
                await ws.send(json.dumps({"tokens": [
                    {"text": "Xin", "is_final": True, "speaker": "1", "start_ms": 100},
                    {"text": " chào", "is_final": True, "speaker": "1", "start_ms": 300},
                    {"text": " nháp", "is_final": False, "speaker": "1", "start_ms": 500},
                    {"text": "Vâng", "is_final": True, "speaker": "2", "start_ms": 900},
                    {"text": "<end>", "is_final": True, "speaker": "2", "start_ms": 950},
                ]}))
                await ws.send(json.dumps({"tokens": [], "finished": True}))
                return


def test_soniox_protocol_auth_header_config_and_finish():
    with FakeSoniox() as server:
        out: list[Segment] = []
        t = SonioxTranscriber("sk_test", terms=TERMS, url=server.url, log=lambda m: None)
        t.start(out.append)
        t.feed(tone(1.0))
        assert t.finish(timeout=10) == []
        assert server.auth_headers == ["Bearer sk_test"]           # khóa đi qua header
        [cfg] = server.configs
        assert "api_key" not in cfg                                 # không dùng trường sắp bị bỏ
        assert cfg["model"] == "stt-rt-v6" and cfg["audio_format"] == "pcm_s16le"
        assert cfg["sample_rate"] == 16000 and cfg["num_channels"] == 1
        assert cfg["language_hints"] == ["vi", "en"] and cfg["enable_speaker_diarization"] is True
        assert cfg["context"]["terms"] == TERMS
        assert server.audio_bytes == [32000]                        # nhận đủ 1 giây âm thanh
        assert [(s.speaker, s.text) for s in out] == [("1", "Xin chào"), ("2", "Vâng")]
        assert out[0].start_sec == pytest.approx(0.1)
        assert t.error is None


def test_soniox_reconnects_after_connection_drop():
    with FakeSoniox(drop_first_connection=True) as server:
        out, logs = [], []
        # max_speed=2: gửi như mic thật (theo thời gian), để kết nối rớt GIỮA chừng chứ không phải sau khi xong.
        t = SonioxTranscriber("sk_test", url=server.url, log=logs.append, max_backoff=0.1, max_speed=2)
        t._sleep = lambda s: asyncio.sleep(0.05)                    # không chờ thật 2 giây
        t.start(out.append)
        t.feed(tone(2.0))
        t.finish(timeout=15)
        assert server.connections == 2
        assert any("nối lại" in m for m in logs)
        assert [s.text for s in out] == ["Xin chào", "Vâng"]
        assert out[0].start_sec > 0.1                               # mốc thời gian cộng dồn sau khi nối lại


def test_soniox_auth_error_is_fatal_not_retried():
    with FakeSoniox(reject_auth=True) as server:
        logs = []
        t = SonioxTranscriber("sai_khoa", url=server.url, log=logs.append)
        t.start(lambda s: None)
        t.feed(tone(0.5))
        t.finish(timeout=10)
        assert server.connections == 1
        assert "401" in t.error


def test_soniox_error_messages_explain_billing_and_bad_key():
    from meeting_copilot.stt.soniox import _explain
    assert "nạp tiền" in _explain(402) and "Billing" in _explain(402)
    assert "SONIOX_API_KEY" in _explain(401) and "không phải App" in _explain(403)


def test_soniox_does_not_open_stream_before_audio_arrives():
    # Soniox tính tiền theo thời gian luồng mở: chờ điện thoại bấm "Bắt đầu ghi" không được tốn tiền.
    with FakeSoniox() as server:
        t = SonioxTranscriber("sk", url=server.url, log=lambda m: None)
        t.start(lambda s: None)
        time.sleep(0.6)
        assert server.connections == 0
        t.feed(tone(0.3))
        t.finish(timeout=10)
        assert server.connections == 1 and t.sessions == 1


def test_soniox_pings_and_reopens_after_long_silence():
    with FakeSoniox() as server:
        out = []
        t = SonioxTranscriber("sk", url=server.url, log=lambda m: None, idle_close_sec=0.6, ping_sec=0.15)
        t.start(out.append)
        t.feed(tone(0.3))
        time.sleep(1.5)                      # im lâu (vd tắt màn hình) → đóng luồng cho đỡ tốn tiền
        assert server.audio_bytes == [int(0.3 * 32000)]   # luồng 1 đã kết thúc gọn bằng khung rỗng
        assert any(m.get("type") == "ping" for m in server.texts)
        t.feed(tone(0.3))                    # có âm thanh lại → tự mở luồng mới
        t.finish(timeout=10)
        assert server.connections == 2 and t.sessions == 2
        assert t.error is None
        assert out[2].start_sec > out[0].start_sec   # mốc thời gian luồng 2 nối tiếp luồng 1


def test_soniox_requires_key():
    with pytest.raises(FatalError, match="SONIOX_API_KEY"):
        SonioxTranscriber("")
