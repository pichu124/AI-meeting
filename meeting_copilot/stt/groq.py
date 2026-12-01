"""Chép lời bằng Groq Whisper (mặc định, gói free). CHỈ chép lời.

Tài liệu: https://console.groq.com/docs/speech-to-text
Hạn mức gói free (12/2026): 20 lượt/phút, 2.000 lượt/ngày, 7.200 giây âm thanh/giờ,
28.800 giây/ngày, file ≤ 25 MB, mỗi lượt tính tối thiểu 10 giây, prompt ≤ 224 token.
"""
from __future__ import annotations

import re

import httpx

from ..profile import PromptBudget, build_whisper_prompt
from .base import AudioChunk, ChunkedTranscriber, FatalError, RateLimitError, TransientError

GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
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
                 language: str = "vi", client: httpx.Client | None = None, timeout: float = 60.0, **kw):
        super().__init__(**kw)
        if not api_key:
            raise FatalError("Thiếu GROQ_API_KEY trong .env (lấy tại console.groq.com → API Keys).")
        self.api_key = api_key
        self.model = model
        self.language = language
        self.budget: PromptBudget = build_whisper_prompt(terms or [])
        self.prompt = self.budget.prompt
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
            kept = []
            for seg in segments:
                # Whisper hay "bịa" chữ trên đoạn im lặng: bỏ đoạn mà chính model cho là không có tiếng nói.
                if seg.get("no_speech_prob", 0) > 0.6 and seg.get("avg_logprob", 0) < -1.0:
                    continue
                kept.append((seg.get("text") or "").strip())
            text = " ".join(t for t in kept if t)
        else:
            text = (body.get("text") or "").strip()
        # Trên nền im lặng, Whisper đôi khi chép lại chính prompt thuật ngữ.
        if text and self.prompt:
            norm_text, norm_prompt = _NORM.sub("", text.casefold()), _NORM.sub("", self.prompt.casefold())
            if len(norm_text) >= 12 and norm_text in norm_prompt:
                return ""
        return text
