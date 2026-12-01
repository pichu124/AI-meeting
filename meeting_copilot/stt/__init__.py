"""Chọn khâu chép lời theo cấu hình hoặc cờ --stt."""
from __future__ import annotations

from dataclasses import dataclass

from ..config import STT_PROVIDERS, ConfigError, Settings
from .base import (AudioChunk, ChunkedTranscriber, ChunkStat, FatalError, RateLimitError, Segment,
                   STTError, Transcriber, TransientError)

__all__ = [
    "AudioChunk", "ChunkedTranscriber", "ChunkStat", "FatalError", "RateLimitError", "Segment",
    "STTError", "Transcriber", "TransientError", "SttSpec", "parse_stt_spec", "parse_stt_list",
    "make_transcriber",
]


@dataclass(frozen=True)
class SttSpec:
    provider: str
    model: str

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}" if self.model else self.provider


def parse_stt_spec(spec: str, settings: Settings) -> SttSpec:
    """Hiểu các cách viết: `groq`, `gemini`, `soniox`, `gemini-3.8-flash`,
    `gemini-3.5-transcribe`, `whisper-large-v3-turbo`, `gemini:tên-model`, `groq:tên-model`."""
    s = spec.strip()
    low = s.lower()
    if not s:
        raise ConfigError("Tên khâu chép lời đang để trống.")
    if ":" in s:
        provider, model = (p.strip() for p in s.split(":", 1))
        provider = provider.lower()
    elif low in STT_PROVIDERS:
        provider, model = low, ""
    elif low.startswith("gemini-"):
        provider, model = "gemini", s
    elif low.startswith("whisper-"):
        provider, model = "groq", s
    elif low.startswith("stt-rt"):
        provider, model = "soniox", s
    else:
        provider, model = low, ""
    if provider not in STT_PROVIDERS:
        raise ConfigError(
            f"Không hiểu khâu chép lời {spec!r}. Dùng: groq, gemini, soniox, "
            f"hoặc tên model như gemini-3.5-transcribe, gemini-3.8-flash, whisper-large-v3-turbo."
        )
    if not model:
        model = {"groq": settings.groq_model, "gemini": settings.gemini_stt_model,
                 "soniox": settings.soniox_model}[provider]
    if provider == "gemini" and not model:
        raise ConfigError(
            "Chưa chọn model Gemini: đặt GEMINI_STT_MODEL trong .env "
            "(gemini-3.5-transcribe hoặc gemini-3.8-flash), hoặc viết thẳng tên model vào --stt."
        )
    return SttSpec(provider, model)


def parse_stt_list(value: str, settings: Settings) -> list[SttSpec]:
    specs: list[SttSpec] = []
    for part in value.split(","):
        if part.strip():
            spec = parse_stt_spec(part, settings)
            if spec not in specs:
                specs.append(spec)
    if not specs:
        raise ConfigError("--stt cần ít nhất một khâu chép lời, vd: groq,gemini-3.5-transcribe,gemini-3.8-flash")
    return specs


def make_transcriber(spec: SttSpec, settings: Settings, terms: list[str], *, from_file: bool = False,
                     log=print) -> Transcriber:
    """Tạo khâu chép lời. `from_file=True` khi nguồn là file đẩy vào một mạch (compare)."""
    chunk_kw = dict(chunk_sec=settings.chunk_sec, overlap_sec=settings.chunk_overlap_sec,
                    silence_rms=settings.silence_rms, log=log)
    try:
        if spec.provider == "groq":
            from .groq import GROQ_MAX_CHUNK_SEC, GroqTranscriber
            if settings.chunk_sec > GROQ_MAX_CHUNK_SEC:
                # Whisper làm việc theo cửa sổ 30 giây; đoạn dài hơn chép hỏng nhiều (mất chữ có dấu).
                log(f"(Groq: dùng đoạn {GROQ_MAX_CHUNK_SEC} giây thay vì CHUNK_SEC={settings.chunk_sec} — "
                    f"Whisper chép đoạn dài kém chính xác. CHUNK_SEC lớn chỉ áp dụng cho Gemini.)")
                chunk_kw["chunk_sec"] = GROQ_MAX_CHUNK_SEC
            t = GroqTranscriber(settings.groq_api_key, spec.model, terms, **chunk_kw)
            warning = t.budget.warning()
            if warning:
                log(warning)
            return t
        if spec.provider == "gemini":
            from .gemini import GeminiTranscriber
            return GeminiTranscriber(settings.gemini_api_key, spec.model, terms, tier=settings.gemini_tier,
                                     **chunk_kw)
        if spec.provider == "soniox":
            from .soniox import SonioxTranscriber
            return SonioxTranscriber(settings.soniox_api_key, spec.model, terms,
                                     max_speed=4.0 if from_file else None, log=log)
    except FatalError as e:
        raise ConfigError(str(e)) from e
    raise ConfigError(f"Không hiểu khâu chép lời {spec.provider!r}.")
