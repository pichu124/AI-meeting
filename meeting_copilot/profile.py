"""Đọc hồ sơ deal và mục `## Thuật ngữ`."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

# Giới hạn tham số `prompt` của Whisper trên Groq (theo tài liệu Groq).
WHISPER_PROMPT_MAX_TOKENS = 224

_TERMS_SECTION = re.compile(r"^##\s*Thuật ngữ.*?$(.*?)(?=^##\s|\Z)", re.S | re.M | re.I)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


def load_profile(path: str | Path) -> str:
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(
            f"Không thấy hồ sơ deal: {p}. Sao chép deal_profile.example.md thành deal_profile.md "
            f"rồi điền thông tin, hoặc chỉ định bằng --profile."
        )
    return p.read_text(encoding="utf-8")


def extract_terms(profile: str, limit: int | None = None) -> list[str]:
    """Lấy các dòng `- ...` dưới mục `## Thuật ngữ`, GIỮ NGUYÊN thứ tự từ trên xuống."""
    m = _TERMS_SECTION.search(profile)
    if not m:
        return []
    body = _HTML_COMMENT.sub("", m.group(1))
    terms: list[str] = []
    seen: set[str] = set()
    for line in body.splitlines():
        line = line.strip()
        if not line or line[0] not in "-*+":
            continue
        term = line[1:].strip()
        key = term.casefold()
        if term and key not in seen:
            seen.add(key)
            terms.append(term)
    return terms[:limit] if limit else terms


def estimate_whisper_tokens(text: str) -> float:
    """Ước lượng số token Whisper của một chuỗi (không cần tải tokenizer).

    Hiệu chỉnh trên thuật ngữ tài chính Việt/Anh với tokenizer đa ngữ của Whisper:
    luôn cao hơn số thật khoảng 3–20%, tức là ước lượng an toàn.
    """
    total = 0.0
    for word in text.split():
        lower = other = non_ascii = 0
        for ch in word:
            if ch.isascii():
                if ch.islower():
                    lower += 1
                else:
                    other += 1
            else:
                nbytes = len(ch.encode("utf-8"))
                non_ascii += nbytes if ch.isupper() else nbytes - 1
        total += max(1.0, lower / 4 + non_ascii + other * 0.6)
    return total


@dataclass
class PromptBudget:
    prompt: str
    used: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    est_tokens: int = 0
    max_tokens: int = WHISPER_PROMPT_MAX_TOKENS

    @property
    def truncated(self) -> bool:
        return bool(self.dropped)

    def warning(self) -> str | None:
        if not self.dropped:
            return None
        shown = ", ".join(self.dropped[:5]) + ("…" if len(self.dropped) > 5 else "")
        return (
            f"⚠️  Groq chỉ nhận prompt tối đa {self.max_tokens} token: dùng {len(self.used)}/"
            f"{len(self.used) + len(self.dropped)} thuật ngữ đầu tiên, BỎ {len(self.dropped)} thuật ngữ cuối "
            f"({shown}). Hãy xếp thuật ngữ quan trọng nhất lên đầu mục '## Thuật ngữ'."
        )


def build_whisper_prompt(terms: list[str], max_tokens: int = WHISPER_PROMPT_MAX_TOKENS) -> PromptBudget:
    """Ghép thuật ngữ theo thứ tự từ trên xuống cho tới khi chạm giới hạn token.

    Dừng ở thuật ngữ đầu tiên không còn chỗ (không nhảy cóc), để thứ tự ưu tiên
    trong hồ sơ được tôn trọng tuyệt đối.
    """
    used: list[str] = []
    total = 0.0
    cut = len(terms)
    for i, term in enumerate(terms):
        cost = estimate_whisper_tokens(term) + 1  # +1 cho dấu phẩy ngăn cách
        if total + cost > max_tokens:
            cut = i
            break
        used.append(term)
        total += cost
    return PromptBudget(
        prompt=", ".join(used),
        used=used,
        dropped=list(terms[cut:]),
        est_tokens=math.ceil(total),
        max_tokens=max_tokens,
    )
