"""Đọc cấu hình từ `.env` (mỗi máy một file riêng) và biến môi trường."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

STT_PROVIDERS = ("groq", "gemini", "soniox")
MAX_CHUNK_SEC = 300
GEMINI_TIERS = ("free", "paid")


class ConfigError(Exception):
    """Cấu hình sai hoặc thiếu — thông báo viết cho người dùng đọc."""


@dataclass
class Settings:
    stt_provider: str = "groq"
    groq_api_key: str = ""
    groq_model: str = "whisper-large-v3"
    gemini_api_key: str = ""
    gemini_tier: str = "free"
    gemini_stt_model: str = ""  # cố ý chưa có mặc định: chọn sau khi xem compare
    soniox_api_key: str = ""
    soniox_model: str = "stt-rt-v6"
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    claude_model: str = "sonnet"
    claude_bin: str = "claude"
    analyze_every_sec: int = 60
    min_new_chars: int = 150
    min_severity: int = 2
    alert_cooldown_sec: int = 60
    chunk_sec: int = 30
    chunk_overlap_sec: float = 1.5
    silence_rms: int = 50
    show_notes: bool = False
    verify_public: bool = False
    phone_token: str = ""
    phone_https_port: int = 8443


def _int(env: Mapping[str, str], key: str, default: int, lo: int, hi: int) -> int:
    raw = (env.get(key) or "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
    except ValueError:
        raise ConfigError(f"{key}={raw!r} không phải số nguyên.") from None
    if not lo <= val <= hi:
        raise ConfigError(f"{key}={val} nằm ngoài khoảng cho phép {lo}–{hi}.")
    return val


def _float(env: Mapping[str, str], key: str, default: float, lo: float, hi: float) -> float:
    raw = (env.get(key) or "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
    except ValueError:
        raise ConfigError(f"{key}={raw!r} không phải số.") from None
    if not lo <= val <= hi:
        raise ConfigError(f"{key}={val} nằm ngoài khoảng cho phép {lo}–{hi}.")
    return val


def _bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = (env.get(key) or "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on", "y", "co", "có"):
        return True
    if raw in ("0", "false", "no", "off", "n", "khong", "không"):
        return False
    raise ConfigError(f"{key}={raw!r} không hợp lệ. Dùng 1 (bật) hoặc 0 (tắt).")


def settings_from_env(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env

    def s(key: str, default: str = "") -> str:
        return (env.get(key) or "").strip() or default

    provider = s("STT_PROVIDER", "groq").lower()
    if provider not in STT_PROVIDERS:
        raise ConfigError(f"STT_PROVIDER={provider!r} không hợp lệ. Chọn một trong: {', '.join(STT_PROVIDERS)}.")
    tier = s("GEMINI_TIER", "free").lower()
    if tier not in GEMINI_TIERS:
        raise ConfigError(f"GEMINI_TIER={tier!r} không hợp lệ. Chọn free hoặc paid.")

    # Tối đa 300 giây: đoạn dài giúp gói free (ít lượt gọi/ngày) dùng được lâu hơn, đổi lại cảnh báo đến chậm hơn.
    # 300 giây WAV 16 kHz mono ≈ 9,6 MB — dưới giới hạn 25 MB của Groq và 20 MB/yêu cầu inline của Gemini.
    chunk_sec = _int(env, "CHUNK_SEC", 30, 10, MAX_CHUNK_SEC)
    overlap = _float(env, "CHUNK_OVERLAP_SEC", 1.5, 0.0, 5.0)
    return Settings(
        stt_provider=provider,
        groq_api_key=s("GROQ_API_KEY"),
        groq_model=s("GROQ_MODEL", "whisper-large-v3"),
        gemini_api_key=s("GEMINI_API_KEY"),
        gemini_tier=tier,
        gemini_stt_model=s("GEMINI_STT_MODEL"),
        soniox_api_key=s("SONIOX_API_KEY"),
        soniox_model=s("SONIOX_MODEL", "stt-rt-v6"),
        telegram_bot_token=s("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=s("TELEGRAM_CHAT_ID"),
        claude_model=s("CLAUDE_MODEL", "sonnet"),
        claude_bin=s("CLAUDE_BIN", "claude"),
        analyze_every_sec=_int(env, "ANALYZE_EVERY_SEC", 60, 15, 3600),
        min_new_chars=_int(env, "MIN_NEW_CHARS", 150, 1, 100000),
        min_severity=_int(env, "MIN_SEVERITY", 2, 1, 3),
        alert_cooldown_sec=_int(env, "ALERT_COOLDOWN_SEC", 60, 0, 3600),
        chunk_sec=chunk_sec,
        chunk_overlap_sec=overlap,
        silence_rms=_int(env, "SILENCE_RMS", 50, 0, 10000),
        show_notes=_bool(env, "SHOW_NOTES", False),
        verify_public=_bool(env, "VERIFY_PUBLIC", False),
        phone_token=s("PHONE_TOKEN"),
        phone_https_port=_int(env, "PHONE_HTTPS_PORT", 8443, 1, 65535),
    )


def load_settings() -> Settings:
    """Nạp `.env` ở thư mục đang đứng (hoặc thư mục cha) rồi đọc cấu hình."""
    from dotenv import find_dotenv, load_dotenv

    load_dotenv(find_dotenv(usecwd=True))
    return settings_from_env()
