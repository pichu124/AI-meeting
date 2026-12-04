"""Điều phối một phiên họp: âm thanh → chép lời → Claude phân tích → Telegram → biên bản."""
from __future__ import annotations

import sys
import threading
from datetime import datetime
from pathlib import Path

from .alerts import AlertFilter, AlertLog
from .analyzer import Analyzer
from .audio import AudioError, FileSource, MicSource
from .claude_cli import ClaudeCLI, ClaudeError
from .config import ConfigError, Settings
from .keepawake import keep_awake
from .profile import extract_terms, load_profile
from .stt import SttSpec, make_transcriber
from .stt.gemini import FREE_TIER_WARNING
from .summary import build_minutes
from .telegram import Notifier
from .transcript import Transcript

FINISH_TIMEOUT_SEC = 180  # chờ chép nốt các đoạn cuối khi kết thúc


def make_outdir(base: Path | None = None, now: datetime | None = None) -> Path:
    base = base or Path.cwd()
    stem = "hop_" + (now or datetime.now()).strftime("%Y%m%d_%H%M")
    outdir = base / stem
    n = 2
    while outdir.exists():
        outdir = base / f"{stem}_{n}"
        n += 1
    outdir.mkdir(parents=True)
    return outdir


def confirm_gemini_free(spec: SttSpec, settings: Settings, real_meeting: bool, ask=input, log=print) -> bool:
    """Gói free của Gemini: luôn in cảnh báo; họp thật thì bắt gõ `y` mới chạy."""
    if spec.provider != "gemini" or settings.gemini_tier != "free":
        return True
    log(FREE_TIER_WARNING)
    if not real_meeting:
        return True
    try:
        answer = ask("Đây là HỌP THẬT với Gemini gói free. Gõ y rồi Enter để vẫn tiếp tục: ")
    except EOFError:
        answer = ""
    return answer.strip().lower() == "y"


def _watch_keyboard(stop: threading.Event) -> None:
    def run():
        try:
            for line in sys.stdin:
                if line.strip().lower() in ("q", "quit", "exit"):
                    stop.set()
                    return
        except (OSError, ValueError):
            pass

    threading.Thread(target=run, name="keyboard", daemon=True).start()


def run_meeting(settings: Settings, spec: SttSpec, *, profile_path: str, file: str | None = None,
                speed: float = 1.0, device=None, use_telegram: bool = True, make_summary: bool = True,
                quiet: bool = False, base_dir: Path | None = None, claude: ClaudeCLI | None = None,
                watch_keyboard: bool = True, show_notes: bool | None = None,
                verify_public: bool | None = None, phone=None) -> Path:
    """Chạy một phiên họp tới khi gõ q + Enter / Ctrl+C / hết file. Trả về thư mục kết quả.

    phone: một PhoneServer đã start() — âm thanh đến từ điện thoại thay cho mic/file.
    """
    with keep_awake():
        return _run_meeting(settings, spec, profile_path=profile_path, file=file, speed=speed, device=device,
                            use_telegram=use_telegram, make_summary=make_summary, quiet=quiet, base_dir=base_dir,
                            claude=claude, watch_keyboard=watch_keyboard, show_notes=show_notes,
                            verify_public=verify_public, phone=phone)


def _run_meeting(settings: Settings, spec: SttSpec, *, profile_path: str, file: str | None, speed: float, device,
                 use_telegram: bool, make_summary: bool, quiet: bool, base_dir: Path | None,
                 claude: ClaudeCLI | None, watch_keyboard: bool, show_notes: bool | None,
                 verify_public: bool | None, phone) -> Path:
    profile = load_profile(profile_path)
    terms = extract_terms(profile)

    own_claude = claude is None
    claude = claude or ClaudeCLI(model=settings.claude_model, binary=settings.claude_bin)
    claude.resolve_binary()  # báo lỗi sớm nếu chưa cài Claude Code

    if not confirm_gemini_free(spec, settings, real_meeting=file is None):
        raise ConfigError("Đã hủy: chưa xác nhận dùng Gemini gói free cho họp thật.")
    transcriber = make_transcriber(spec, settings, terms)
    if phone and hasattr(transcriber, "warn_on_silence"):
        transcriber.warn_on_silence = False

    notifier = Notifier(settings.telegram_bot_token, settings.telegram_chat_id, enabled=use_telegram)
    if use_telegram and not notifier.enabled:
        print("(Chưa cấu hình Telegram — cảnh báo chỉ in ra màn hình.)")

    show_notes = settings.show_notes if show_notes is None else show_notes
    verify_public = settings.verify_public if verify_public is None else verify_public
    outdir = make_outdir(base_dir)
    transcript = Transcript(outdir / "transcript.txt")
    analyzer = Analyzer(
        transcript, claude, profile,
        AlertFilter(settings.min_severity, settings.alert_cooldown_sec),
        AlertLog(outdir / "canh_bao.log"), notifier,
        interval_sec=settings.analyze_every_sec, min_new_chars=settings.min_new_chars,
        note_path=(outdir / "nhan_xet.log") if show_notes else None,
        on_note=(lambda note: phone.broadcast("note", note)) if phone else None,
    )
    if phone:
        notifier.mirror = lambda text: phone.broadcast("alert", text)
        phone.on_warning = notifier.send

        def on_gap(gap):
            transcript.add_note(gap.label, gap.start_sec)
            transcript.save()
        phone.on_gap = on_gap

    print(f"Chép lời: {transcriber.label} ({len(terms)} thuật ngữ) | Phân tích: Claude ({settings.claude_model}) "
          f"mỗi {settings.analyze_every_sec}s{' + nhận xét' if show_notes else ''} | Kết quả: {outdir}/")

    def on_segment(seg):
        added = transcript.add_segment(seg)
        if added:
            transcript.save()
            if phone:
                if seg.speaker is not None:
                    # Soniox gửi từng mẩu nhỏ: hiện cả lượt nói hiện tại, thay dòng cũ nếu vẫn cùng lượt.
                    phone.broadcast("line", transcript.last_line(), replace=not added.startswith("\n"))
                else:
                    phone.broadcast("line", added.strip())
            if not quiet:
                print(added, end="" if seg.speaker is not None else "\n", flush=True)

    stop = threading.Event()
    audio_error: list[str] = []
    source = phone if phone else (FileSource(file, speed) if file else MicSource(device))

    def audio_loop():
        try:
            source.run(transcriber.feed, stop)
        except AudioError as e:
            audio_error.append(str(e))
        except Exception as e:
            audio_error.append(f"{type(e).__name__}: {e}")
        finally:
            stop.set()  # hết file hoặc mic lỗi → kết thúc phiên

    transcriber.start(on_segment)
    analyzer.start()
    notifier.send(f"🟢 Copilot bật — hồ sơ: {Path(profile_path).name}")
    audio_thread = threading.Thread(target=audio_loop, name="audio", daemon=True)
    audio_thread.start()
    if watch_keyboard:
        _watch_keyboard(stop)
        print("(Gõ q rồi Enter để kết thúc họp và tạo biên bản.)")

    interrupted = False
    stt_failed = False
    try:
        while not stop.wait(0.2):
            if transcriber.error and not stt_failed:
                stt_failed = True
                if transcriber.streaming:
                    print("\n❌ Khâu chép lời dừng vì lỗi không thể thử lại (xem thông báo ở trên).")
                    break
                # Chép lời theo đoạn: vẫn thu âm tiếp, các đoạn sẽ được lưu lại để chép sau.
                notifier.send("❌ Chép lời đã dừng (xem màn hình laptop). Vẫn đang thu âm để chép sau; "
                              "từ giờ KHÔNG có cảnh báo mới.")
    except KeyboardInterrupt:
        interrupted = True
        print("\n(Ctrl+C — đang dừng và lưu transcript; bấm Ctrl+C lần nữa để bỏ qua biên bản.)")
    stop.set()
    if phone:
        phone.broadcast("status", "Laptop đang chép nốt phần cuối" + (" và viết biên bản…" if make_summary else "…"))
    final_text = "Đã lưu transcript."

    try:
        audio_thread.join(5)
        print("\n⏳ Đang chép nốt phần âm thanh cuối...")
        leftovers = transcriber.finish(timeout=FINISH_TIMEOUT_SEC)
        # Luôn soi nốt phần chưa soi (tối đa 60 giây cuối), kể cả họp thật — trừ khi bấm Ctrl+C.
        analyzer.stop(final_pass=not interrupted)
    except KeyboardInterrupt:
        interrupted = True
        leftovers = []
        make_summary = False
    finally:
        transcript.save()

    for msg in audio_error:
        print(f"❌ Lỗi âm thanh: {msg}")
    if leftovers:
        keep = outdir / "am_thanh_chua_chep"
        keep.mkdir(exist_ok=True)
        for chunk in leftovers:
            (keep / f"doan_{chunk.index:04d}_{int(chunk.start_sec):05d}s.wav").write_bytes(chunk.wav())
        print(f"⚠️  {len(leftovers)} đoạn âm thanh chưa chép được (mất mạng?) — đã giữ lại trong {keep}/ "
              f"để chép sau bằng lệnh compare hoặc run --file.")
    print(f"💾 Transcript: {transcript.path}")
    if analyzer.latencies:
        avg = sum(analyzer.latencies) / len(analyzer.latencies)
        print(f"(Claude: {analyzer.calls} lượt soi, trung bình {avg:.1f}s/lượt, chậm nhất {max(analyzer.latencies):.1f}s)")

    try:
        if make_summary:
            print("\n📝 Đang tạo biên bản sau họp (Claude)...")
            try:
                md = build_minutes(claude, profile, transcript.full_text(), verify=verify_public)
            except ClaudeError as e:
                md = None
                print(f"❌ Không tạo được biên bản: {e}\n   Transcript vẫn còn nguyên trong {transcript.path}.")
            if md:
                path = outdir / "bien_ban.md"
                path.write_text(md, encoding="utf-8")
                print(f"✅ Biên bản: {path}")
                notifier.send(f"✅ Họp xong. Biên bản đã lưu tại {path}")
                final_text = f"Biên bản đã lưu trên laptop: {outdir.name}/bien_ban.md"
    except KeyboardInterrupt:
        print("\n(Bỏ qua biên bản theo yêu cầu. Transcript đã lưu.)")
    finally:
        if own_claude:
            claude.close()
        if phone:
            phone.close(final_text)
    return outdir
