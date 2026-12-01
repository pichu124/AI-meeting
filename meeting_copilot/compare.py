"""Lệnh compare: chạy CÙNG một file ghi âm qua nhiều khâu chép lời, đặt transcript cạnh nhau.

Mục đích: để người dùng tự đánh giá chất lượng tiếng Việt. Không có phân tích nào ở đây.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .audio import BYTES_PER_SEC, decode_file
from .config import ConfigError, Settings
from .profile import extract_terms
from .stt import ChunkedTranscriber, Segment, SttSpec, make_transcriber
from .stt.gemini import FREE_TIER_WARNING
from .transcript import Transcript, fmt_time


@dataclass
class CompareResult:
    label: str
    seconds: float = 0.0
    transcript: str = ""
    chunk_texts: dict[int, str] = field(default_factory=dict)   # số thứ tự đoạn → lời chép thô
    chunk_seconds: dict[int, float] = field(default_factory=dict)
    failed_chunks: int = 0
    silent_chunks: int = 0
    retries: int = 0
    error: str | None = None
    note: str = ""


def transcribe_all(transcriber, pcm: bytes, chunk_sec: float, timeout: float) -> CompareResult:
    """Đẩy toàn bộ âm thanh qua một khâu chép lời và gom kết quả."""
    res = CompareResult(label=transcriber.label)
    transcript = Transcript()
    segments: list[Segment] = []

    def on_segment(seg: Segment):
        segments.append(seg)
        transcript.add_segment(seg)

    t0 = time.monotonic()
    transcriber.start(on_segment)
    step = BYTES_PER_SEC  # 1 giây mỗi lần
    for i in range(0, len(pcm), step):
        transcriber.feed(pcm[i: i + step])
    leftovers = transcriber.finish(timeout=timeout)
    res.seconds = time.monotonic() - t0
    res.transcript = transcript.full_text()
    res.error = transcriber.error
    res.failed_chunks = len(leftovers)

    if isinstance(transcriber, ChunkedTranscriber):
        for st in transcriber.stats:
            res.chunk_texts[st.index] = st.text
            res.chunk_seconds[st.index] = st.seconds
            res.retries += max(0, st.attempts - 1)
            if st.status == "silent":
                res.silent_chunks += 1
        if res.failed_chunks and not res.error and transcriber.last_error:
            res.note = f"chưa chép được {res.failed_chunks} đoạn — lỗi gần nhất: {transcriber.last_error}"
    else:
        # Dịch vụ dạng luồng (Soniox): xếp lời chép vào cùng các ô thời gian để so cạnh nhau.
        turns: dict[int, list[list]] = {}  # ô thời gian → [[người nói, lời], ...]
        for seg in segments:
            idx = int((seg.start_sec or 0) // chunk_sec)
            cell = turns.setdefault(idx, [])
            if cell and cell[-1][0] == seg.speaker:
                cell[-1][1] += seg.text
            else:
                cell.append([seg.speaker, seg.text])
        for idx, cell in turns.items():
            res.chunk_texts[idx] = "\n".join(
                (f"[Người {spk}] " if spk is not None else "") + text.strip() for spk, text in cell)
        res.note = "luồng liên tục, có tách người nói"
    return res


def _cell(text: str) -> str:
    text = (text or "").strip().replace("|", "\\|").replace("\n", "<br>")
    return text or "—"


def render_markdown(file: str, duration: float, chunk_sec: float, n_terms: int,
                    results: list[CompareResult], now: datetime | None = None) -> str:
    now = now or datetime.now()
    lines = [
        "# So sánh các khâu chép lời",
        "",
        f"- File: `{Path(file).name}` — dài {fmt_time(duration)} ({duration:.0f} giây)",
        f"- Thời điểm chạy: {now.strftime('%Y-%m-%d %H:%M')}",
        f"- Cắt đoạn {chunk_sec:g} giây; {n_terms} thuật ngữ lấy từ hồ sơ deal",
        "- File này chứa nội dung cuộc họp → KHÔNG đưa lên Git (đã có trong .gitignore).",
        "",
        "## Thời gian xử lý",
        "",
        "| Khâu chép lời | Tổng thời gian | So với thời lượng file | TB mỗi đoạn | Thử lại | Đoạn lỗi | Ghi chú |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        if r.error and not r.transcript:
            lines.append(f"| `{r.label}` | — | — | — | — | — | ❌ {_cell(r.error)} |")
            continue
        times = [s for s in r.chunk_seconds.values() if s > 0]
        avg = f"{sum(times) / len(times):.1f}s" if times else "—"
        ratio = f"nhanh gấp {duration / r.seconds:.1f} lần" if r.seconds > 0 else "—"
        notes = [n for n in (r.note, f"{r.silent_chunks} đoạn im lặng bỏ qua" if r.silent_chunks else "",
                             f"❌ {r.error}" if r.error else "") if n]
        lines.append(f"| `{r.label}` | {r.seconds:.1f}s | {ratio} | {avg} | {r.retries} | "
                     f"{r.failed_chunks} | {_cell('; '.join(notes))} |")

    ok = [r for r in results if r.transcript or r.chunk_texts]
    lines += ["", "## Transcript đặt cạnh nhau (theo từng đoạn)", ""]
    if ok:
        lines.append("| Thời gian | " + " | ".join(f"`{r.label}`" for r in ok) + " |")
        lines.append("|---|" + "---|" * len(ok))
        indices = sorted({i for r in ok for i in r.chunk_texts})
        for i in indices:
            span = f"{fmt_time(i * chunk_sec)}–{fmt_time(min(duration, (i + 1) * chunk_sec))}"
            lines.append(f"| {span} | " + " | ".join(_cell(r.chunk_texts.get(i, "")) for r in ok) + " |")
        lines.append("")
        lines.append("_Mỗi ô là lời chép thô của một đoạn (đầu đoạn có thể lặp 1–2 giây cuối đoạn trước)._")
    else:
        lines.append("_Không khâu nào chép được._")

    lines += ["", "## Transcript đầy đủ (đã ghép, bỏ phần trùng)", ""]
    for r in results:
        lines += [f"### `{r.label}`", ""]
        if r.transcript:
            lines += ["```text", r.transcript, "```", ""]
        else:
            lines += [f"_Không có kết quả{': ' + r.error if r.error else ''}._", ""]
    return "\n".join(lines).rstrip() + "\n"


def run_compare(settings: Settings, file: str, specs: list[SttSpec], profile_path: str | None,
                out_path: str = "compare.md") -> Path:
    terms: list[str] = []
    if profile_path and Path(profile_path).is_file():
        terms = extract_terms(Path(profile_path).read_text(encoding="utf-8"))
    else:
        print(f"(Không thấy hồ sơ deal {profile_path!r} — chạy không có danh sách thuật ngữ.)")

    pcm = decode_file(file)
    duration = len(pcm) / BYTES_PER_SEC
    print(f"File {file}: {fmt_time(duration)} — so sánh {', '.join(s.label for s in specs)}")
    if any(s.provider == "gemini" for s in specs) and settings.gemini_tier == "free":
        print(FREE_TIER_WARNING)

    results: list[CompareResult] = []
    for spec in specs:
        print(f"\n▶ {spec.label} ...", flush=True)
        try:
            transcriber = make_transcriber(spec, settings, terms, from_file=True)
        except ConfigError as e:
            print(f"   ❌ {e}")
            results.append(CompareResult(label=spec.label, error=str(e)))
            continue
        # Cho phép chờ lâu hơn thời lượng file: gói free có thể bị 429 phải chờ.
        res = transcribe_all(transcriber, pcm, settings.chunk_sec, timeout=max(180.0, duration * 2))
        results.append(res)
        status = f"❌ {res.error}" if res.error else f"{len(res.transcript)} ký tự"
        print(f"   xong trong {res.seconds:.1f}s — {status}"
              + (f", {res.failed_chunks} đoạn chưa chép được" if res.failed_chunks else ""))

    out = Path(out_path)
    out.write_text(render_markdown(file, duration, settings.chunk_sec, len(terms), results), encoding="utf-8")
    print(f"\n✅ Đã ghi {out} — mở ra để tự đánh giá chất lượng tiếng Việt.")
    return out
