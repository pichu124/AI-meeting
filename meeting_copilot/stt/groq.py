"""Chép lời bằng Groq Whisper (mặc định, gói free). CHỈ chép lời.

Tài liệu: https://console.groq.com/docs/speech-to-text
Hạn mức gói free (12/2026): 20 lượt/phút, 2.000 lượt/ngày, 7.200 giây âm thanh/giờ,
28.800 giây/ngày, file ≤ 25 MB, mỗi lượt tính tối thiểu 10 giây, prompt ≤ 224 token.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

import httpx

from ..profile import PromptBudget, build_whisper_prompt
from .base import AudioChunk, ChunkedTranscriber, FatalError, RateLimitError, TransientError

GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
# Whisper xử lý theo cửa sổ 30 giây; gửi đoạn dài hơn thì chất lượng sụt mạnh (đo trên ghi âm họp thật).
GROQ_MAX_CHUNK_SEC = 30
UNCLEAR = "[không rõ]"
_NORM = re.compile(r"[\W_]+", re.UNICODE)


def _retry_after(resp: httpx.Response) -> float | None:
    raw = resp.headers.get("retry-after")
    try:
        return float(raw) if raw else None
    except ValueError:
        return None


def _error_message(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error", {})
        msg = err.get("message") if isinstance(err, dict) else str(err)
    except Exception:
        msg = resp.text
    return f"HTTP {resp.status_code}: {(msg or '').strip()[:200]}"


class GroqTranscriber(ChunkedTranscriber):
    name = "groq"

    def __init__(self, api_key: str, model: str = "whisper-large-v3", terms: list[str] | None = None,
                 language: str = "vi", client: httpx.Client | None = None, timeout: float = 180.0, **kw):
        super().__init__(**kw)
        if not api_key:
            raise FatalError("Thiếu GROQ_API_KEY trong .env (lấy tại console.groq.com → API Keys).")
        self.api_key = api_key
        self.model = model
        self.language = language
        self.budget: PromptBudget = build_whisper_prompt(terms or [])
        self.prompt = self.budget.prompt
        self._term_keys = [k for k in (_NORM.sub("", t.casefold()) for t in self.budget.used) if len(k) >= 3]
        self._client = client or httpx.Client(timeout=timeout)

    def transcribe_chunk(self, chunk: AudioChunk, prev_text: str) -> str:
        data = {
            "model": self.model,
            "language": self.language,
            "response_format": "verbose_json",
            "temperature": "0",
        }
        if self.prompt:
            data["prompt"] = self.prompt
        files = {"file": (f"chunk_{chunk.index:04d}.wav", chunk.wav(), "audio/wav")}
        try:
            resp = self._client.post(GROQ_URL, headers={"Authorization": f"Bearer {self.api_key}"},
                                     data=data, files=files)
        except httpx.HTTPError as e:
            raise TransientError(type(e).__name__) from e
        if resp.status_code == 429:
            raise RateLimitError(_error_message(resp), retry_after=_retry_after(resp))
        if resp.status_code in (408, 409) or resp.status_code >= 500:
            raise TransientError(_error_message(resp))
        if resp.status_code >= 400:
            raise FatalError("Groq từ chối yêu cầu — " + _error_message(resp))
        try:
            body = resp.json()
        except ValueError as e:
            raise TransientError("phản hồi không phải JSON") from e
        return self._clean(body)

    def _clean(self, body: dict) -> str:
        segments = body.get("segments")
        if isinstance(segments, list) and segments:
            texts = [(seg.get("text") or "").strip() for seg in segments if not _model_says_silent(seg)]
        else:
            texts = [(body.get("text") or "").strip()]
        kept: list[str] = []
        for t in texts:
            if not t or self._is_hallucination(t):
                continue
            if _is_garbled(t):
                # Có người nói nhưng Whisper chép ra mảnh vụn (vd "B c th nh th b scan tr"): báo cho Claude biết.
                if not kept or kept[-1] != UNCLEAR:
                    kept.append(UNCLEAR)
                continue
            kept.append(t)
        return " ".join(kept)

    def _is_hallucination(self, text: str) -> bool:
        """Câu Whisper hay tự "bịa" khi đoạn âm thanh không có người nói."""
        low = text.casefold()
        if any(p in low for p in _HALLUCINATION_PHRASES):
            return True
        words = [w for w in (_NORM.sub("", w) for w in low.split()) if w]
        # Câu rất ngắn kiểu lời chào cuối video YouTube: "... và các bạn nhé."
        if len(words) <= 6 and low.rstrip(" .!?…").endswith(_SHORT_OUTRO):
            return True
        # Chép lại chính danh sách thuật ngữ trong prompt (toàn văn, hoặc một thuật ngữ đứng một mình).
        norm = "".join(words)
        if norm and self.prompt:
            if len(norm) >= 12 and norm in _NORM.sub("", self.prompt.casefold()):
                return True
            if len(words) <= 2 and any(SequenceMatcher(None, norm, t).ratio() >= 0.75 for t in self._term_keys):
                return True
        return False


def _is_garbled(text: str) -> bool:
    """Câu bị mất gần hết chữ có dấu, chỉ còn các mảnh 1–2 phụ âm ("C b c th v b h tr m k n h")."""
    words = [w for w in (_NORM.sub("", w) for w in text.split()) if w and not w.isdigit()]
    if len(words) < 6:
        return False
    fragments = sum(1 for w in words if len(w) <= 2 and w.isascii() and not any(v in w.lower() for v in "aeiouy"))
    return fragments / len(words) >= 0.4


def _model_says_silent(seg: dict) -> bool:
    # Chính Whisper đánh giá đoạn này không có tiếng nói và chép không tự tin.
    return seg.get("no_speech_prob", 0) > 0.6 and seg.get("avg_logprob", 0) < -1.0


# Các câu Whisper tiếng Việt hay bịa ra (học từ phụ đề YouTube). So khớp sau khi chuyển chữ thường.
_HALLUCINATION_PHRASES = (
    "đăng ký kênh", "đăng kí kênh", "ủng hộ kênh", "theo dõi kênh", "bấm chuông", "nhấn chuông",
    "like và share", "like, share", "subscribe", "cảm ơn các bạn đã theo dõi", "cảm ơn các bạn đã xem",
    "hẹn gặp lại các bạn trong", "ghiền mì gõ", "subtitles by", "amara.org", "vietsub",
    "phần bình luận", "comment bên dưới", "bình luận bên dưới",
)
_SHORT_OUTRO = ("các bạn nhé", "các bạn nha")
