"""Cấu hình, cờ --stt, lệnh compare và toàn luồng run --file (dịch vụ ngoài đều được mock)."""
import shutil
import wave
from pathlib import Path

import pytest

import meeting_copilot.compare as compare_mod
import meeting_copilot.session as session_mod
from conftest import FakeTranscriber, tone
from meeting_copilot.claude_cli import ClaudeResult
from meeting_copilot.cli import build_parser, main
from meeting_copilot.compare import CompareResult, render_markdown, run_compare, transcribe_all
from meeting_copilot.config import ConfigError, Settings, settings_from_env
from meeting_copilot.session import confirm_gemini_free, make_outdir, run_meeting
from meeting_copilot.stt import SttSpec, make_transcriber, parse_stt_list, parse_stt_spec

ROOT = Path(__file__).resolve().parent.parent
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="cần ffmpeg")


# ------------------------------------------------------------------ cấu hình
def test_defaults_when_nothing_configured():
    s = settings_from_env({})
    assert s.stt_provider == "groq" and s.groq_model == "whisper-large-v3"      # Groq là mặc định
    assert s.gemini_stt_model == "" and s.gemini_tier == "free"                 # Gemini chưa có model mặc định
    assert s.claude_model == "sonnet" and s.analyze_every_sec == 60
    assert (s.min_new_chars, s.min_severity, s.alert_cooldown_sec, s.chunk_sec) == (150, 2, 60, 30)


def test_chunk_sec_accepts_up_to_300_seconds():
    assert settings_from_env({"CHUNK_SEC": "300"}).chunk_sec == 300
    assert settings_from_env({"CHUNK_SEC": "120"}).chunk_sec == 120
    with pytest.raises(ConfigError, match="10–300"):
        settings_from_env({"CHUNK_SEC": "301"})


def test_long_chunks_fit_provider_upload_limits():
    from meeting_copilot.audio import BYTES_PER_SEC, pcm_to_wav
    wav = pcm_to_wav(b"\x00" * (300 * BYTES_PER_SEC))
    assert len(wav) < 25 * 1024 * 1024                    # Groq: file tối đa 25 MB
    assert len(wav) * 4 / 3 < 20 * 1024 * 1024            # Gemini: inline base64, tối đa 20 MB/yêu cầu


def test_phone_https_port_setting():
    assert settings_from_env({}).phone_https_port == 8443
    assert settings_from_env({"PHONE_HTTPS_PORT": "10443"}).phone_https_port == 10443
    assert build_parser().parse_args(["run", "--phone", "--https-port", "9443"]).https_port == 9443


def test_verify_public_setting():
    assert settings_from_env({}).verify_public is False
    assert settings_from_env({"VERIFY_PUBLIC": "1"}).verify_public is True


def test_show_notes_setting():
    assert settings_from_env({}).show_notes is False
    assert settings_from_env({"SHOW_NOTES": "1"}).show_notes is True
    assert settings_from_env({"SHOW_NOTES": "0"}).show_notes is False
    with pytest.raises(ConfigError):
        settings_from_env({"SHOW_NOTES": "lúc có lúc không"})


def test_env_overrides_and_validation():
    s = settings_from_env({"STT_PROVIDER": "Gemini", "GEMINI_TIER": "paid", "GEMINI_STT_MODEL": "gemini-3.8-flash",
                           "ANALYZE_EVERY_SEC": "90", "CHUNK_SEC": " 20 "})
    assert (s.stt_provider, s.gemini_tier, s.gemini_stt_model, s.analyze_every_sec, s.chunk_sec) == \
           ("gemini", "paid", "gemini-3.8-flash", 90, 20)
    for bad in ({"STT_PROVIDER": "whisper-local"}, {"GEMINI_TIER": "pro"}, {"MIN_SEVERITY": "5"},
                {"ANALYZE_EVERY_SEC": "nhanh"}, {"CHUNK_SEC": "3"}):
        with pytest.raises(ConfigError):
            settings_from_env(bad)


def test_env_example_lists_every_setting_and_gitignore_protects_secrets():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for key in ("STT_PROVIDER", "GROQ_API_KEY", "GROQ_MODEL", "GEMINI_API_KEY", "GEMINI_TIER", "GEMINI_STT_MODEL",
                "SONIOX_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "CLAUDE_MODEL", "ANALYZE_EVERY_SEC",
                "MIN_NEW_CHARS", "MIN_SEVERITY", "ALERT_COOLDOWN_SEC", "CHUNK_SEC"):
        assert f"\n{key}=" in example
    assert "ANTHROPIC_API_KEY" not in example
    assert settings_from_env(dict(l.split("=", 1) for l in example.splitlines()
                                  if "=" in l and not l.startswith("#"))).stt_provider == "groq"
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    for pattern in (".env", "hop_*/", "deal_profile*.md", "!deal_profile.example.md", ".venv/", "*.wav", "*.m4a", "*.mp3"):
        assert pattern in ignore


# ------------------------------------------------------------------ --stt
def test_parse_stt_spec_variants():
    s = Settings(gemini_stt_model="gemini-3.8-flash")
    assert parse_stt_spec("groq", s) == SttSpec("groq", "whisper-large-v3")
    assert parse_stt_spec("gemini", s) == SttSpec("gemini", "gemini-3.8-flash")
    assert parse_stt_spec("gemini-3.5-transcribe", s) == SttSpec("gemini", "gemini-3.5-transcribe")
    assert parse_stt_spec(" Gemini-3.8-Flash ", s).provider == "gemini"
    assert parse_stt_spec("whisper-large-v3-turbo", s) == SttSpec("groq", "whisper-large-v3-turbo")
    assert parse_stt_spec("groq:whisper-large-v3-turbo", s) == SttSpec("groq", "whisper-large-v3-turbo")
    assert parse_stt_spec("soniox", s) == SttSpec("soniox", "stt-rt-v6")
    with pytest.raises(ConfigError, match="Không hiểu"):
        parse_stt_spec("ollama", s)


def test_gemini_without_model_is_an_error_not_a_silent_default():
    with pytest.raises(ConfigError, match="GEMINI_STT_MODEL"):
        parse_stt_spec("gemini", Settings())


def test_parse_stt_list_for_compare():
    specs = parse_stt_list("groq, gemini-3.5-transcribe,gemini-3.8-flash,groq", Settings())
    assert [s.label for s in specs] == ["groq:whisper-large-v3", "gemini:gemini-3.5-transcribe", "gemini:gemini-3.8-flash"]
    with pytest.raises(ConfigError):
        parse_stt_list(" , ", Settings())


def test_make_transcriber_reports_missing_key_and_groq_truncation():
    with pytest.raises(ConfigError, match="GROQ_API_KEY"):
        make_transcriber(SttSpec("groq", "whisper-large-v3"), Settings(), [])
    logs = []
    t = make_transcriber(SttSpec("groq", "whisper-large-v3"), Settings(groq_api_key="k", chunk_sec=20),
                         [f"thuật ngữ quan trọng số {i}" for i in range(80)], log=logs.append)
    assert t.chunk_bytes == 20 * 32000
    assert any("224" in m and "lên đầu" in m for m in logs)       # in cảnh báo khi bị cắt bớt


def test_groq_is_capped_at_30_second_chunks_but_gemini_keeps_chunk_sec():
    logs = []
    s = Settings(groq_api_key="k", gemini_api_key="k", chunk_sec=300)
    groq = make_transcriber(SttSpec("groq", "whisper-large-v3"), s, [], log=logs.append)
    assert groq.chunk_bytes == 30 * 32000
    assert any("Groq: dùng đoạn 30 giây" in m for m in logs)
    gem = make_transcriber(SttSpec("gemini", "gemini-3.5-transcribe"), s, [], log=logs.append)
    assert gem.chunk_bytes == 300 * 32000
    logs.clear()
    make_transcriber(SttSpec("groq", "whisper-large-v3"), Settings(groq_api_key="k", chunk_sec=20), [], log=logs.append)
    assert not any("Groq: dùng đoạn" in m for m in logs)


def test_cli_flags():
    p = build_parser()
    a = p.parse_args(["run", "--profile", "deal_abc.md", "--file", "x.m4a", "--speed", "2", "--device", "3",
                      "--stt", "gemini-3.8-flash", "--no-telegram", "--no-summary", "--quiet"])
    assert (a.profile, a.file, a.speed, a.device, a.stt) == ("deal_abc.md", "x.m4a", 2.0, "3", "gemini-3.8-flash")
    assert a.no_telegram and a.no_summary and a.quiet and not a.list_devices and not a.notes
    assert p.parse_args(["run", "--notes"]).notes
    assert p.parse_args(["run", "--verify"]).verify and not a.verify
    pr = p.parse_args(["prepare", "--company", "Kalapa", "--topic", "BNPL"])
    assert (pr.company, pr.topic, pr.profile, pr.yes) == ("Kalapa", "BNPL", "deal_profile.md", False)
    with pytest.raises(SystemExit):
        p.parse_args(["prepare"])                                   # bắt buộc --company
    assert p.parse_args(["run", "--list-devices"]).list_devices
    c = p.parse_args(["compare", "--file", "x.m4a", "--stt", "groq,gemini-3.5-transcribe,gemini-3.8-flash"])
    assert c.out == "compare.md" and c.profile == "deal_profile.md"
    with pytest.raises(SystemExit):
        p.parse_args(["compare", "--file", "x.m4a"])               # compare bắt buộc --stt


def test_cli_reports_config_error_cleanly(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("STT_PROVIDER", "gemini")
    monkeypatch.delenv("GEMINI_STT_MODEL", raising=False)
    assert main(["run", "--file", "x.wav", "--no-telegram"]) == 2
    assert "GEMINI_STT_MODEL" in capsys.readouterr().err


# ------------------------------------------------------------------ Gemini gói free
def test_gemini_free_tier_warning_and_confirmation():
    spec, logs = SttSpec("gemini", "gemini-3.8-flash"), []
    free, paid = Settings(gemini_tier="free"), Settings(gemini_tier="paid")
    assert confirm_gemini_free(spec, free, real_meeting=True, ask=lambda _: "y", log=logs.append) is True
    assert "người kiểm duyệt" in logs[0].lower() and "cải thiện sản phẩm" in logs[0]
    assert confirm_gemini_free(spec, free, real_meeting=True, ask=lambda _: "", log=logs.append) is False
    assert confirm_gemini_free(spec, free, real_meeting=True, ask=lambda _: "n", log=logs.append) is False

    def never(_):
        raise AssertionError("không được hỏi")

    logs.clear()
    assert confirm_gemini_free(spec, free, real_meeting=False, ask=never, log=logs.append) is True  # run --file
    assert len(logs) == 1                                                                           # vẫn in cảnh báo
    logs.clear()
    assert confirm_gemini_free(spec, paid, real_meeting=True, ask=never, log=logs.append) is True   # paid: im lặng
    assert confirm_gemini_free(SttSpec("groq", "w"), free, real_meeting=True, ask=never, log=logs.append) is True
    assert logs == []


# ------------------------------------------------------------------ compare
def write_wav(path: Path, seconds: float) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(tone(seconds))
    return path


def test_transcribe_all_collects_chunks_and_merged_transcript():
    t = FakeTranscriber(script=["doanh thu 980 tỷ đồng", "tỷ đồng tăng 12%"], chunk_sec=2, overlap_sec=0.5)
    r = transcribe_all(t, tone(4), chunk_sec=2, timeout=10)
    assert r.label == "fake:m1" and r.failed_chunks == 0 and r.error is None
    assert r.chunk_texts == {0: "doanh thu 980 tỷ đồng", 1: "tỷ đồng tăng 12%"}     # lời chép thô từng đoạn
    assert r.transcript == "[00:00] doanh thu 980 tỷ đồng\n[00:01] tăng 12%"        # bản ghép đã bỏ phần trùng


def test_transcribe_all_reports_why_chunks_failed():
    from meeting_copilot.stt import TransientError

    class Overloaded(FakeTranscriber):
        def transcribe_chunk(self, chunk, prev_text):
            raise TransientError("HTTP 503 — model đang quá tải phía Google")

    r = transcribe_all(Overloaded(chunk_sec=2, overlap_sec=0, wait=None, max_backoff=0.2), tone(4), 2, timeout=0.4)
    assert r.failed_chunks == 2 and r.transcript == ""
    assert "quá tải" in r.note and "2 đoạn" in r.note


def test_render_markdown_side_by_side_with_timing():
    a = CompareResult("groq:whisper-large-v3", seconds=6.0, transcript="[00:00] a một\n[00:30] a hai",
                      chunk_texts={0: "a một", 1: "a | hai"}, chunk_seconds={0: 2.0, 1: 4.0}, retries=1)
    b = CompareResult("gemini:gemini-3.8-flash", seconds=12.0, transcript="[00:00] [Người A] b một",
                      chunk_texts={0: "[Người A] b một\n[Người B] ừ"}, chunk_seconds={0: 5.0})
    c = CompareResult("gemini:gemini-3.5-transcribe", error="Thiếu GEMINI_API_KEY")
    md = render_markdown("hop_thu.m4a", 60.0, 30, 8, [a, b, c])
    assert "| `groq:whisper-large-v3` | 6.0s | nhanh gấp 10.0 lần | 3.0s | 1 | 0 |" in md
    assert "❌ Thiếu GEMINI_API_KEY" in md
    assert "| Thời gian | `groq:whisper-large-v3` | `gemini:gemini-3.8-flash` |" in md
    assert "| 00:00–00:30 | a một | [Người A] b một<br>[Người B] ừ |" in md
    assert "| 00:30–01:00 | a \\| hai | — |" in md
    assert "### `gemini:gemini-3.5-transcribe`" in md and "KHÔNG đưa lên Git" in md


@needs_ffmpeg
def test_run_compare_writes_report_for_three_engines(tmp_path, monkeypatch):
    wav = write_wav(tmp_path / "thu.wav", 5)
    profile = tmp_path / "deal_profile.md"
    profile.write_text("## Thuật ngữ\n- Công ty ABC\n- lock-up\n", encoding="utf-8")
    made = []

    def fake_make(spec, settings, terms, from_file=False, log=print):
        made.append((spec.label, terms, from_file))
        if spec.model == "gemini-3.5-transcribe":
            raise ConfigError("Thiếu GEMINI_API_KEY trong .env")
        t = FakeTranscriber(chunk_sec=2, overlap_sec=0.5)
        t.name, t.model = spec.provider, spec.model
        return t

    monkeypatch.setattr(compare_mod, "make_transcriber", fake_make)
    settings = Settings(chunk_sec=2, gemini_tier="paid")
    specs = parse_stt_list("groq,gemini-3.5-transcribe,gemini-3.8-flash", settings)
    out = run_compare(settings, str(wav), specs, str(profile), str(tmp_path / "compare.md"))
    md = out.read_text(encoding="utf-8")
    assert [m[0] for m in made] == ["groq:whisper-large-v3", "gemini:gemini-3.5-transcribe", "gemini:gemini-3.8-flash"]
    assert all(m[1] == ["Công ty ABC", "lock-up"] and m[2] for m in made)
    assert "dài 00:05" in md and "2 thuật ngữ" in md
    assert "| Thời gian | `groq:whisper-large-v3` | `gemini:gemini-3.8-flash` |" in md   # cạnh nhau
    assert "❌ Thiếu GEMINI_API_KEY" in md                    # một khâu lỗi không làm hỏng cả lệnh


# ------------------------------------------------------------------ toàn luồng run --file
class FakeClaude:
    def __init__(self):
        self.calls = []

    def resolve_binary(self):
        return "claude"

    def ask(self, system_prompt, user_text, timeout=None, tools=()):
        self.calls.append((system_prompt, user_text))
        if "IM LẶNG LÀ MẶC ĐỊNH" in system_prompt:
            return ClaudeResult('{"alerts":[{"type":"SAI_SO","severity":3,"message":"Họ nói LNST 90 tỷ ≠ hồ sơ 72 tỷ","quote":"90 tỷ"}]}', 1.0, 0.5)
        return ClaudeResult("# Biên bản\n1. Tóm tắt", 2.0, 1.5)

    def close(self):
        pass


@needs_ffmpeg
def test_run_file_full_pipeline(tmp_path, monkeypatch, capsys):
    wav = write_wav(tmp_path / "thu.wav", 6)
    profile = tmp_path / "deal_abc.md"
    profile.write_text("## Số liệu chuẩn\nLNST 72 tỷ\n## Thuật ngữ\n- Công ty ABC\n", encoding="utf-8")
    script = ["Lợi nhuận sau thuế năm 2025 của Công ty ABC là 90 tỷ đồng, " + "anh ạ " * 30,
              "anh ạ chúng tôi đề nghị định giá 15 lần lợi nhuận " + "nhé " * 20, "cảm ơn anh"]
    monkeypatch.setattr(session_mod, "make_transcriber",
                        lambda spec, settings, terms, **kw: FakeTranscriber(script=script, chunk_sec=2, overlap_sec=0.5))
    claude = FakeClaude()
    outdir = run_meeting(Settings(chunk_sec=2), SttSpec("groq", "whisper-large-v3"), profile_path=str(profile),
                         file=str(wav), speed=50, use_telegram=False, make_summary=True, quiet=True,
                         base_dir=tmp_path, claude=claude, watch_keyboard=False)
    assert outdir.name.startswith("hop_") and outdir.parent == tmp_path
    transcript = (outdir / "transcript.txt").read_text(encoding="utf-8")
    assert "90 tỷ đồng" in transcript and "định giá 15 lần" in transcript and transcript.count("[00:") == 3
    log = (outdir / "canh_bao.log").read_text(encoding="utf-8")
    assert "ĐÃ GỬI" in log and "Họ nói LNST 90 tỷ ≠ hồ sơ 72 tỷ" in log
    assert (outdir / "bien_ban.md").read_text(encoding="utf-8") == "# Biên bản\n1. Tóm tắt\n"
    analysis, minutes = claude.calls[0], claude.calls[-1]
    assert "LNST 72 tỷ" in analysis[0] and "90 tỷ đồng" in analysis[1]          # Claude nhận hồ sơ + đoạn mới
    assert minutes[1].startswith("TRANSCRIPT:\n[00:00]")
    shown = capsys.readouterr().out
    assert ">>> ⚠️ Họ nói LNST 90 tỷ ≠ hồ sơ 72 tỷ" in shown and "Biên bản:" in shown


@needs_ffmpeg
def test_run_file_keeps_audio_when_offline_and_still_saves_transcript(tmp_path, monkeypatch):
    from meeting_copilot.stt import TransientError

    wav = write_wav(tmp_path / "thu.wav", 4)
    profile = tmp_path / "deal_profile.md"
    profile.write_text("## Thuật ngữ\n- ABC\n", encoding="utf-8")

    class Flaky(FakeTranscriber):
        def transcribe_chunk(self, chunk, prev_text):
            if chunk.index == 0:
                return "đoạn đầu chép được trước khi mất mạng"
            raise TransientError("ConnectError")

    monkeypatch.setattr(session_mod, "make_transcriber",
                        lambda spec, settings, terms, **kw: Flaky(chunk_sec=2, overlap_sec=0, wait=None, max_backoff=0.2))
    monkeypatch.setattr(session_mod, "FINISH_TIMEOUT_SEC", 0.5)
    outdir = run_meeting(Settings(chunk_sec=2), SttSpec("groq", "w"), profile_path=str(profile), file=str(wav),
                         speed=50, use_telegram=False, make_summary=False, quiet=True, base_dir=tmp_path,
                         claude=FakeClaude(), watch_keyboard=False)
    assert "đoạn đầu chép được" in (outdir / "transcript.txt").read_text(encoding="utf-8")   # không sập, vẫn lưu
    kept = sorted(p.name for p in (outdir / "am_thanh_chua_chep").iterdir())
    assert kept == ["doan_0001_00002s.wav"]                                                   # giữ đoạn chưa chép
    assert not (outdir / "bien_ban.md").exists()


@needs_ffmpeg
def test_run_keeps_recording_after_quota_is_exhausted(tmp_path, monkeypatch, capsys):
    from meeting_copilot.stt import RateLimitError

    wav = write_wav(tmp_path / "thu.wav", 6)
    profile = tmp_path / "deal_profile.md"
    profile.write_text("## Thuật ngữ\n- ABC\n", encoding="utf-8")
    script = ["đoạn đầu chép được", RateLimitError("limit: 20 requests per day", retry_after=11185)]
    monkeypatch.setattr(session_mod, "make_transcriber",
                        lambda spec, settings, terms, **kw: FakeTranscriber(script=script, chunk_sec=2, overlap_sec=0,
                                                                            log=print))
    outdir = run_meeting(Settings(chunk_sec=2, gemini_tier="paid"), SttSpec("gemini", "gemini-3.8-flash"),
                         profile_path=str(profile), file=str(wav), speed=4, use_telegram=False, make_summary=False, quiet=True,
                         base_dir=tmp_path, claude=FakeClaude(), watch_keyboard=False)
    assert "đoạn đầu chép được" in (outdir / "transcript.txt").read_text(encoding="utf-8")
    kept = sorted(p.name for p in (outdir / "am_thanh_chua_chep").iterdir())
    assert kept == ["doan_0001_00002s.wav", "doan_0002_00004s.wav"]     # thu tiếp tới hết, không bỏ đoạn nào
    shown = capsys.readouterr().out
    assert "hết hạn mức" in shown and "Vẫn đang thu âm" in shown


def test_make_outdir_never_overwrites(tmp_path):
    from datetime import datetime
    now = datetime(2026, 12, 1, 9, 30)
    assert make_outdir(tmp_path, now).name == "hop_20261201_0930"
    assert make_outdir(tmp_path, now).name == "hop_20261201_0930_2"
