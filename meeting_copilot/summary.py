"""Biên bản sau họp — do Claude viết (một lần gọi `claude -p`; transcript quá dài thì chia nhỏ)."""
from __future__ import annotations

from .claude_cli import WEB_TOOLS, ClaudeCLI
from .prompts import minutes_system_prompt, minutes_verify_prompt

MIN_TRANSCRIPT_CHARS = 200
# Một cuộc họp 60 phút ≈ 50–60 nghìn ký tự. Dài hơn ngưỡng này thì tóm tắt từng phần trước.
MAX_CHARS_PER_CALL = 150_000
SUMMARY_TIMEOUT_SEC = 600
VERIFY_TIMEOUT_SEC = 1200  # tra web thêm vài phút


def split_transcript(text: str, max_chars: int) -> list[str]:
    """Chia transcript thành các phần ≤ max_chars, cắt ở ranh giới dòng."""
    if len(text) <= max_chars:
        return [text]
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for line in text.splitlines():
        while len(line) > max_chars:  # một dòng dài bất thường: cắt cứng
            if current:
                parts.append("\n".join(current))
                current, size = [], 0
            parts.append(line[:max_chars])
            line = line[max_chars:]
        if size + len(line) + 1 > max_chars and current:
            parts.append("\n".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    if current:
        parts.append("\n".join(current))
    return parts


def build_minutes(claude: ClaudeCLI, profile: str, transcript_text: str,
                  max_chars: int = MAX_CHARS_PER_CALL, log=print, verify: bool = False) -> str | None:
    """Trả về nội dung bien_ban.md, hoặc None nếu transcript quá ngắn.

    verify=True: lượt viết biên bản (lượt cuối) được bật công cụ tra web để thêm mục 6 — kiểm chứng
    các khẳng định công khai của đối tác. Các lượt tóm tắt từng phần vẫn không có công cụ nào.
    """
    final_system = minutes_verify_prompt(profile) if verify else minutes_system_prompt(profile)
    final_kw = dict(timeout=VERIFY_TIMEOUT_SEC, tools=WEB_TOOLS) if verify else dict(timeout=SUMMARY_TIMEOUT_SEC)
    text = transcript_text.strip()
    if len(text) < MIN_TRANSCRIPT_CHARS:
        log("Transcript quá ngắn, bỏ qua bước biên bản.")
        return None
    if verify:
        log("(Claude được tra web để kiểm chứng khẳng định công khai của đối tác — có thể mất vài phút.)")
    parts = split_transcript(text, max_chars)
    if len(parts) == 1:
        result = claude.ask(final_system, f"TRANSCRIPT:\n{text}", **final_kw)
        log(f"(Claude viết biên bản trong {result.timing()})")
        return result.text.strip() + "\n"

    log(f"(Transcript dài {len(text):,} ký tự — chia {len(parts)} phần để tóm tắt trước.)")
    notes: list[str] = []
    part_system = minutes_system_prompt(profile, part=True)
    for i, part in enumerate(parts, 1):
        result = claude.ask(part_system, f"PHẦN {i}/{len(parts)} CỦA TRANSCRIPT:\n{part}",
                            timeout=SUMMARY_TIMEOUT_SEC)
        log(f"(Phần {i}/{len(parts)}: {result.timing()})")
        notes.append(f"### Ghi chú phần {i}/{len(parts)}\n{result.text.strip()}")
    merged = "\n\n".join(notes)
    result = claude.ask(
        final_system,
        "Transcript quá dài nên đã được ghi chú chi tiết theo từng phần (theo thứ tự thời gian). "
        "Hãy coi các ghi chú dưới đây là TRANSCRIPT để viết biên bản.\n\n" + merged,
        **final_kw,
    )
    log(f"(Claude ghép biên bản trong {result.timing()})")
    return result.text.strip() + "\n"
