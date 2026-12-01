"""Chép lời bằng Gemini API (SDK chính thức google-genai). CHỈ chép lời.

Hai kiểu model, chọn qua GEMINI_STT_MODEL:
  - gemini-3.5-transcribe : model chuyên chép lời. Bật danh sách thuật ngữ (custom_vocabulary),
                            KHÔNG bật tách người nói (API không cho dùng hai thứ cùng lúc).
  - gemini-3.8-flash (và các Flash khác): chép lời bằng prompt — nhãn người nói,
                            ngữ cảnh đoạn trước, đánh dấu [không rõ].
Âm thanh gửi inline (không upload lên Files API) và `store=False` để Google không lưu
phiên tương tác (mặc định Interactions API lưu 1 ngày ở gói free, 55 ngày ở gói paid).

Tài liệu: https://ai.google.dev/gemini-api/docs/transcribe , .../audio , .../interactions
"""
from __future__ import annotations

import base64
import re

from ..prompts import GEMINI_FLASH_SYSTEM, gemini_flash_context
from ..transcript import last_sentences
from .base import AudioChunk, ChunkedTranscriber, FatalError, RateLimitError, TransientError

MAX_CUSTOM_VOCABULARY = 1000
LANGUAGE_CODES = ["vi-VN", "en-US"]

FREE_TIER_WARNING = """\
╔══════════════════════════════════════════════════════════════════════════════╗
║  CẢNH BÁO — GEMINI GÓI FREE (GEMINI_TIER=free)                               ║
║  Theo điều khoản Gemini API, với gói miễn phí Google CÓ THỂ dùng âm thanh    ║
║  và lời chép để cải thiện sản phẩm, và NGƯỜI KIỂM DUYỆT CÓ THỂ ĐỌC dữ liệu.  ║
║  Google ghi rõ: không gửi thông tin nhạy cảm / bảo mật lên dịch vụ miễn phí. ║
║  → Chỉ dùng gói free để THỬ NGHIỆM với nội dung không nhạy cảm.              ║
║  → Họp thật: bật Cloud Billing rồi đặt GEMINI_TIER=paid (xem HUONG_DAN.md).  ║
╚══════════════════════════════════════════════════════════════════════════════╝"""


def is_transcribe_model(model: str) -> bool:
    return "transcribe" in model.lower()


def _retry_delay(message: str) -> float | None:
    m = re.search(r"retry(?:[ _]in|Delay)?\D{0,12}(\d+(?:\.\d+)?)\s*s", message or "", re.I)
    return float(m.group(1)) if m else None


class GeminiTranscriber(ChunkedTranscriber):
    name = "gemini"

    def __init__(self, api_key: str, model: str, terms: list[str] | None = None, tier: str = "free",
                 client=None, **kw):
        super().__init__(**kw)
        if not model:
            raise FatalError(
                "Chưa chọn model Gemini. Đặt GEMINI_STT_MODEL trong .env "
                "(gemini-3.5-transcribe hoặc gemini-3.8-flash), hoặc dùng --stt gemini-3.5-transcribe."
            )
        self.model = model
        self.tier = tier
        self.terms = list(terms or [])
        self.transcribe_mode = is_transcribe_model(model)
        if client is None:
            if not api_key:
                raise FatalError("Thiếu GEMINI_API_KEY trong .env (lấy tại aistudio.google.com → Get API key).")
            from google import genai  # import muộn: không dùng Gemini thì không cần SDK

            client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
        self._client = client
        self._system = GEMINI_FLASH_SYSTEM.format(
            terms=", ".join(self.terms) if self.terms else "(không có danh sách)"
        )

    # Tách riêng để kiểm thử được nội dung yêu cầu mà không cần gọi mạng.
    def build_request(self, chunk: AudioChunk, prev_text: str) -> dict:
        audio = {
            "type": "audio",
            "data": base64.b64encode(chunk.wav()).decode("ascii"),
            "mime_type": "audio/wav",
        }
        if self.transcribe_mode:
            tcfg: dict = {"language_codes": list(LANGUAGE_CODES)}
            if self.terms:
                # Có custom_vocabulary thì KHÔNG được bật diarization (API sẽ từ chối).
                tcfg["custom_vocabulary"] = self.terms[:MAX_CUSTOM_VOCABULARY]
            return {
                "model": self.model,
                "input": [audio],
                "generation_config": {"transcription_config": tcfg},
                "store": False,
            }
        context = gemini_flash_context(last_sentences(prev_text, n=2))
        return {
            "model": self.model,
            "system_instruction": self._system,
            "input": [{"type": "text", "text": context}, audio],
            "generation_config": {"temperature": 0, "thinking_level": "low"},
            "store": False,
        }

    def transcribe_chunk(self, chunk: AudioChunk, prev_text: str) -> str:
        request = self.build_request(chunk, prev_text)
        try:
            resp = self._client.interactions.create(**request)
        except Exception as e:
            raise self._map_error(e) from e
        text = getattr(resp, "output_text", None) or ""
        return self._clean(text)

    @staticmethod
    def _map_error(e: Exception) -> Exception:
        status = getattr(e, "status_code", None) or getattr(e, "code", None)
        msg = (str(e) or type(e).__name__).strip()[:240]
        if not isinstance(status, int):
            # Không có mã HTTP: mất mạng / timeout / lỗi kết nối → thử lại.
            return TransientError(type(e).__name__)
        if status == 429:
            return RateLimitError(msg, retry_after=_retry_delay(msg))
        if status in (408, 409) or status >= 500:
            return TransientError(f"HTTP {status}")
        return FatalError(f"Gemini từ chối yêu cầu — HTTP {status}: {msg}")

    @staticmethod
    def _clean(text: str) -> str:
        text = text.strip()
        # Flash đôi khi bọc kết quả trong ``` hoặc trả về ghi chú "không có lời nói".
        text = re.sub(r"^```[a-z]*\s*|\s*```$", "", text).strip()
        if text.strip("\"'«»“” ").lower() in ("", "(im lặng)", "[im lặng]", "(không có lời nói)", "[không có lời nói]"):
            return ""
        return text
