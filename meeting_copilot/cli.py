"""Dòng lệnh Meeting Copilot.

  python -m meeting_copilot run                         # họp thật, thu từ mic
  python -m meeting_copilot run --file thu_am.m4a       # chạy thử bằng file ghi âm (cần ffmpeg)
  python -m meeting_copilot compare --file thu_am.m4a --stt groq,gemini-3.5-transcribe,gemini-3.8-flash

Kết thúc họp: gõ q rồi Enter (Ctrl+C cũng lưu được transcript).
"""
from __future__ import annotations

import argparse
import sys

from .audio import AudioError
from .claude_cli import ClaudeError
from .config import ConfigError, load_settings

DEFAULT_PROFILE = "deal_profile.md"


def _utf8_console() -> None:
    # Windows: console mặc định không in được tiếng Việt / emoji.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="meeting_copilot",
        description="Meeting Copilot — trợ lý AI cho họp trực tiếp. Chép lời: Groq/Gemini/Soniox. Phân tích: chỉ Claude.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="chạy một phiên họp (mic, hoặc --file để chạy thử)")
    run.add_argument("--profile", default=DEFAULT_PROFILE, help=f"file hồ sơ deal (mặc định {DEFAULT_PROFILE})")
    run.add_argument("--file", help="chạy thử bằng file ghi âm thay cho mic (cần ffmpeg)")
    run.add_argument("--speed", type=float, default=1.0, help="tốc độ phát file khi chạy thử (vd 2)")
    run.add_argument("--device", default=None, help="tên hoặc số thứ tự mic (xem --list-devices)")
    run.add_argument("--list-devices", action="store_true", help="liệt kê mic rồi thoát")
    run.add_argument("--stt", default=None,
                     help="ghi đè khâu chép lời: groq | gemini | soniox | gemini-3.5-transcribe | gemini-3.8-flash ...")
    run.add_argument("--no-telegram", action="store_true", help="không gửi Telegram, chỉ in ra màn hình")
    run.add_argument("--no-summary", action="store_true", help="không tạo biên bản sau họp")
    run.add_argument("--quiet", action="store_true", help="không in transcript trực tiếp ra màn hình")
    run.add_argument("--phone", action="store_true",
                     help="nhận âm thanh từ điện thoại (trình duyệt) qua Tailscale thay cho mic laptop")
    run.add_argument("--port", type=int, default=None, help="cổng nội bộ cho --phone (mặc định 8770)")
    run.add_argument("--https-port", type=int, default=None,
                     help="cổng HTTPS của tailscale serve cho --phone (mặc định 8443, hoặc PHONE_HTTPS_PORT)")
    run.add_argument("--verify", action="store_true",
                     help="khi viết biên bản, cho Claude tra web kiểm chứng khẳng định công khai của đối tác (mục 6)")
    run.add_argument("--notes", action="store_true",
                     help="in nhận xét ngắn của Claude sau MỖI lượt soi (chỉ trên màn hình, không gửi Telegram)")

    prep = sub.add_parser("prepare", help="trước họp: Claude tra web thông tin công khai về đối tác, ghi vào hồ sơ")
    prep.add_argument("--company", required=True, help='tên đối tác, vd "Kalapa"')
    prep.add_argument("--topic", default="",
                      help="chủ đề cần chú ý (chỉ thông tin công khai, KHÔNG ghi số liệu/điều khoản deal)")
    prep.add_argument("--profile", default=DEFAULT_PROFILE, help=f"hồ sơ deal để ghi vào (mặc định {DEFAULT_PROFILE})")
    prep.add_argument("--yes", action="store_true", help="ghi luôn, không hỏi lại")

    cmp_ = sub.add_parser("compare", help="chạy một file qua nhiều khâu chép lời, xuất compare.md")
    cmp_.add_argument("--file", required=True, help="file ghi âm (cần ffmpeg)")
    cmp_.add_argument("--stt", required=True,
                      help="danh sách cách nhau bởi dấu phẩy, vd: groq,gemini-3.5-transcribe,gemini-3.8-flash[,soniox]")
    cmp_.add_argument("--profile", default=DEFAULT_PROFILE, help="hồ sơ deal để lấy mục '## Thuật ngữ'")
    cmp_.add_argument("--out", default="compare.md", help="file kết quả (mặc định compare.md)")
    return p


def start_phone(settings, port: int | None, https_port: int | None = None):
    from .phone import (DEFAULT_PORT, PhoneServer, check_not_public, load_or_create_token, phone_url,
                        tailscale_dns_name, tailscale_serve_command)
    port = port or DEFAULT_PORT
    danger = check_not_public(port)
    if danger:
        raise ConfigError(danger)  # không bao giờ để trang thu âm lộ ra internet
    https_port = https_port or settings.phone_https_port
    token = load_or_create_token(settings.phone_token)
    server = PhoneServer(token, port=port)
    server.start()
    dns = tailscale_dns_name()
    print("📱 Chế độ điện thoại — mở địa chỉ sau bằng Chrome trên Android (lưu dấu trang để lần sau mở nhanh):")
    print(f"   {phone_url(token, dns, https_port)}")
    print(f"   Lần đầu (một lần duy nhất) chạy trên laptop:  {tailscale_serve_command(port, https_port)}")
    if not dns:
        print("   (Không đọc được tên máy từ Tailscale — thay <tên-laptop>.<tên-mạng> bằng tên trong app Tailscale.)")
    print("   Điện thoại phải bật Tailscale. Không chia sẻ địa chỉ này: ai có nó (trong mạng Tailscale) đều gửi âm thanh được.")
    return server


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run" and args.list_devices:
            from .audio import list_devices
            print(list_devices())
            return 0

        from .stt import parse_stt_list, parse_stt_spec

        settings = load_settings()
        if args.command == "prepare":
            from .claude_cli import ClaudeCLI
            from .research import run_prepare
            with ClaudeCLI(model=settings.claude_model, binary=settings.claude_bin) as claude:
                claude.resolve_binary()
                run_prepare(claude, args.company, args.profile, topic=args.topic, assume_yes=args.yes)
            return 0
        if args.command == "compare":
            from .compare import run_compare
            run_compare(settings, args.file, parse_stt_list(args.stt, settings), args.profile, args.out)
            return 0

        from .session import run_meeting
        if args.speed <= 0:
            raise ConfigError("--speed phải lớn hơn 0.")
        device = int(args.device) if args.device is not None and str(args.device).isdigit() else args.device
        spec = parse_stt_spec(args.stt or settings.stt_provider, settings)
        phone = None
        if args.phone:
            if args.file:
                raise ConfigError("--phone và --file không dùng cùng lúc.")
            phone = start_phone(settings, args.port, args.https_port)
        run_meeting(settings, spec, profile_path=args.profile, file=args.file, speed=args.speed,
                    device=device, use_telegram=not args.no_telegram, make_summary=not args.no_summary,
                    quiet=args.quiet, show_notes=True if args.notes else None,
                    verify_public=True if args.verify else None, phone=phone)
        return 0
    except (ConfigError, AudioError, ClaudeError, FileNotFoundError) as e:
        print(f"❌ {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n(Đã dừng.)", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
