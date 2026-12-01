"""Lệnh prepare: trước cuộc họp, Claude tra web thông tin CÔNG KHAI về đối tác và ghi vào hồ sơ deal.

Chỉ gửi cho Claude tên đối tác và chủ đề người dùng gõ — KHÔNG gửi hồ sơ deal — để câu tìm kiếm
không thể chứa số liệu hay giới hạn đàm phán của bên mình. Người dùng duyệt kết quả trước khi ghi.
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from .claude_cli import WEB_TOOLS, ClaudeCLI
from .prompts import research_system_prompt, research_user_message

SECTION = "## Thông tin công khai"
RESEARCH_TIMEOUT_SEC = 600
_SECTION_RE = re.compile(r"^##\s*Thông tin công khai.*?(?=^##\s|\Z)", re.S | re.M | re.I)
_TERMS_HEADING = re.compile(r"^##\s*Thuật ngữ", re.M | re.I)

NEW_PROFILE = """# HỒ SƠ DEAL — {company}

> Điền các mục dưới đây trước cuộc họp (xem deal_profile.example.md để biết cách viết).

## Bối cảnh cuộc họp
-

## Số liệu chuẩn (nguồn tin cậy)
| Chỉ tiêu | Giá trị | Nguồn / kỳ |
|---|---|---|

## Luận điểm của bên mình
-

## Luận điểm đối tác hay dùng → cách phản bác
-

## Giới hạn đàm phán (KHÔNG tiết lộ)
-

## Thuật ngữ
<!-- Mỗi dòng một thuật ngữ / tên riêng. XẾP QUAN TRỌNG NHẤT LÊN ĐẦU. -->
- {company}
"""


def clean_section(text: str) -> str:
    """Chuẩn hóa câu trả lời của Claude thành đúng một mục `## Thông tin công khai`."""
    text = re.sub(r"^```[a-z]*\s*|\s*```$", "", text.strip()).strip()
    i = text.find(SECTION)
    if i > 0:
        text = text[i:]          # bỏ lời dẫn phía trước nếu có
    elif i < 0:
        text = f"{SECTION}\n\n{text}"
    # Không cho Claude chèn thêm mục "## ..." khác (vd ghi đè ## Thuật ngữ / ## Giới hạn).
    lines = text.splitlines()
    body = [lines[0]] + [("### " + l[3:]) if l.startswith("## ") else l for l in lines[1:]]
    return "\n".join(body).strip() + "\n"


def upsert_section(profile: str, section: str) -> str:
    """Thay mục `## Thông tin công khai` nếu đã có; nếu chưa thì chèn ngay trước `## Thuật ngữ` (hoặc cuối file)."""
    section = section.strip() + "\n\n"
    if _SECTION_RE.search(profile):
        return _SECTION_RE.sub(lambda _: section, profile, count=1).rstrip() + "\n"
    m = _TERMS_HEADING.search(profile)
    if m:
        return (profile[: m.start()] + section + profile[m.start():]).rstrip() + "\n"
    return profile.rstrip() + "\n\n" + section.rstrip() + "\n"


def research(claude: ClaudeCLI, company: str, topic: str = "", today: date | None = None, log=print) -> str:
    today_s = (today or date.today()).isoformat()
    result = claude.ask(research_system_prompt(today_s), research_user_message(company, topic),
                        timeout=RESEARCH_TIMEOUT_SEC, tools=WEB_TOOLS)
    log(f"(Claude tra cứu xong trong {result.timing()})")
    return clean_section(result.text)


def run_prepare(claude: ClaudeCLI, company: str, profile_path: str, topic: str = "", assume_yes: bool = False,
                ask=input, log=print, today: date | None = None) -> bool:
    """Tra cứu rồi (sau khi người dùng đồng ý) ghi vào hồ sơ. Trả về True nếu đã ghi."""
    if not company.strip():
        raise ValueError("Cần --company: tên đối tác cần tra cứu.")
    log(f"🔎 Claude đang tra web thông tin công khai về: {company} (thường mất 30 giây – 3 phút)...")
    log("   Chỉ tên đối tác và chủ đề bạn gõ được gửi đi; hồ sơ deal KHÔNG được gửi ở bước này.")
    section = research(claude, company, topic, today=today, log=log)
    log("\n" + section)
    path = Path(profile_path)
    if not assume_yes:
        try:
            answer = ask(f"Ghi mục này vào {path}? Gõ y rồi Enter để ghi: ")
        except EOFError:
            answer = ""
        if answer.strip().lower() != "y":
            log("Không ghi. (Có thể chép tay đoạn trên vào hồ sơ.)")
            return False
    if path.is_file():
        new = upsert_section(path.read_text(encoding="utf-8"), section)
    else:
        new = upsert_section(NEW_PROFILE.format(company=company.strip()), section)
        log(f"(Chưa có {path} — tạo hồ sơ mới; nhớ điền số liệu, luận điểm, giới hạn đàm phán.)")
    path.write_text(new, encoding="utf-8")
    log(f"✅ Đã ghi mục '{SECTION}' vào {path}. Mở ra kiểm tra lại nguồn trước khi họp.")
    return True
