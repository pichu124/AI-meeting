"""Đọc thuật ngữ từ hồ sơ deal và giới hạn 224 token của Groq."""
from pathlib import Path

import pytest

from meeting_copilot.profile import (WHISPER_PROMPT_MAX_TOKENS, build_whisper_prompt, estimate_whisper_tokens,
                                     extract_terms, load_profile)

EXAMPLE = Path(__file__).resolve().parent.parent / "deal_profile.example.md"

PROFILE = """# HỒ SƠ
## Giới hạn đàm phán
- Giá không cao hơn 13x

## Thuật ngữ
<!-- Mỗi dòng một thuật ngữ
- dòng trong chú thích không tính -->
- Công ty ABC
-   phát hành riêng lẻ
* EV/EBITDA
- lock-up
- Công ty ABC
dòng thường không tính
-

## Mục khác
- không phải thuật ngữ
"""


def test_extract_terms_in_order_without_duplicates():
    assert extract_terms(PROFILE) == ["Công ty ABC", "phát hành riêng lẻ", "EV/EBITDA", "lock-up"]


def test_extract_terms_limit_and_missing_section():
    assert extract_terms(PROFILE, limit=2) == ["Công ty ABC", "phát hành riêng lẻ"]
    assert extract_terms("# Hồ sơ\n## Số liệu\n- a\n") == []


def test_extract_terms_heading_variants_and_last_section():
    assert extract_terms("## thuật ngữ / tên riêng\n- HOSE\n- UPCoM") == ["HOSE", "UPCoM"]


def test_example_profile_has_all_sections_and_terms():
    text = load_profile(EXAMPLE)
    for heading in ("## Bối cảnh cuộc họp", "## Số liệu chuẩn", "## Luận điểm của bên mình",
                    "## Luận điểm đối tác hay dùng", "## Giới hạn đàm phán", "## Thuật ngữ"):
        assert heading in text
    assert extract_terms(text)[:3] == ["Công ty ABC", "phát hành riêng lẻ", "EV/EBITDA"]


def test_load_profile_missing_file_gives_helpful_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="deal_profile.example.md"):
        load_profile(tmp_path / "khong_co.md")


def test_prompt_keeps_all_terms_when_under_limit():
    terms = ["Công ty ABC", "phát hành riêng lẻ", "EV/EBITDA"]
    b = build_whisper_prompt(terms)
    assert b.prompt == "Công ty ABC, phát hành riêng lẻ, EV/EBITDA"
    assert b.used == terms and b.dropped == [] and not b.truncated and b.warning() is None
    assert 0 < b.est_tokens <= WHISPER_PROMPT_MAX_TOKENS


def test_prompt_takes_terms_top_down_until_limit_and_warns():
    terms = [f"thuật ngữ quan trọng số {i}" for i in range(80)]
    b = build_whisper_prompt(terms)
    assert b.truncated
    assert b.used == terms[: len(b.used)]            # đúng thứ tự từ trên xuống
    assert b.dropped == terms[len(b.used):]          # phần bị bỏ là phần cuối
    assert b.est_tokens <= WHISPER_PROMPT_MAX_TOKENS
    assert estimate_whisper_tokens(b.prompt) <= WHISPER_PROMPT_MAX_TOKENS
    w = b.warning()
    assert "224" in w and str(len(b.dropped)) in w and "lên đầu" in w


def test_prompt_stops_at_first_term_that_does_not_fit():
    # Thuật ngữ thứ 2 quá dài: KHÔNG nhảy cóc lấy thuật ngữ thứ 3 dù nó vừa.
    terms = ["HOSE", "dài " * 300, "UPCoM"]
    b = build_whisper_prompt(terms)
    assert b.used == ["HOSE"] and b.dropped == terms[1:]


def test_prompt_empty_terms():
    b = build_whisper_prompt([])
    assert b.prompt == "" and not b.truncated


def test_token_estimate_is_safe_against_real_whisper_tokenizer():
    # Chuỗi này đo bằng tokenizer đa ngữ thật của Whisper là 73 token.
    terms = ["phát hành riêng lẻ", "EV/EBITDA", "biên lợi nhuận gộp", "ĐHĐCĐ", "Ủy ban Chứng khoán Nhà nước",
             "trái phiếu chuyển đổi", "lock-up", "due diligence", "room ngoại", "Công ty ABC"]
    real = 73
    est = build_whisper_prompt(terms).est_tokens
    assert est >= real              # không bao giờ ước lượng thấp hơn thật → không vượt 224
    assert est <= real * 1.25       # và không lãng phí quá nhiều chỗ
