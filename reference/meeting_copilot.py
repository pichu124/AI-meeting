#!/usr/bin/env python3
"""
Meeting Copilot — trợ lý AI cho họp trực tiếp (bản mẫu)

  Mic laptop -> Soniox (chép lời realtime, Việt + Anh, tách người nói)
             -> Claude (soi số liệu / luận điểm theo hồ sơ deal)
             -> Telegram (cảnh báo ngắn, rung điện thoại / đồng hồ)
  Kết thúc  -> lưu transcript + biên bản sau họp

Cách chạy:
  python meeting_copilot.py                       # họp thật, thu từ mic
  python meeting_copilot.py --file thu_am.m4a     # chạy thử bằng file ghi âm (cần ffmpeg)
  python meeting_copilot.py --no-telegram         # chỉ in cảnh báo ra màn hình
  python meeting_copilot.py --list-devices        # xem danh sách mic

Kết thúc họp: gõ  q  rồi Enter (an toàn nhất, có biên bản sau họp).
"""
import argparse
import asyncio
import json
import os
import re
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import httpx
import websockets
from anthropic import AsyncAnthropic
from dotenv import load_dotenv

load_dotenv()

SONIOX_URL = "wss://stt-rt.soniox.com/transcribe-websocket"
SONIOX_MODEL = os.getenv("SONIOX_MODEL", "stt-rt-v6")
SAMPLE_RATE = 16000
CHUNK_MS = 100
CHUNK_BYTES = SAMPLE_RATE * 2 * CHUNK_MS // 1000  # int16 mono

CFG = {
    "soniox_key": os.getenv("SONIOX_API_KEY"),
    "anthropic_key": os.getenv("ANTHROPIC_API_KEY"),
    "tg_token": os.getenv("TELEGRAM_BOT_TOKEN"),
    "tg_chat": os.getenv("TELEGRAM_CHAT_ID"),
    "model": os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5"),
    "interval": int(os.getenv("ANALYZE_EVERY_SEC", "40")),
    "min_new_chars": int(os.getenv("MIN_NEW_CHARS", "150")),
    "min_severity": int(os.getenv("MIN_SEVERITY", "2")),
    "cooldown": int(os.getenv("ALERT_COOLDOWN_SEC", "60")),
}

ICONS = {"SAI_SO": "⚠️", "THIEU_CAN_CU": "❓", "CHAM_GIOI_HAN": "🛑", "GOI_Y": "💬"}

SYSTEM_PROMPT = """Bạn là trợ lý thầm lặng của bên mình trong một cuộc họp/đàm phán TRỰC TIẾP với đối tác.
Bạn nhận: (1) HỒ SƠ DEAL do bên mình chuẩn bị, (2) transcript chép lời tự động — có thể sai chính tả,
nghe nhầm số, nhầm nhãn người nói. Tự suy ra ai là bên mình, ai là đối tác dựa vào nội dung.

Nhiệm vụ: chỉ ra điều bên mình cần phản hồi NGAY trong ĐOẠN MỚI:
- SAI_SO: đối tác nêu số liệu/sự kiện mâu thuẫn với hồ sơ deal hoặc dữ kiện công khai chắc chắn.
- THIEU_CAN_CU: luận điểm quan trọng không có căn cứ, suy diễn sai logic, đánh tráo khái niệm, gây áp lực vô căn cứ.
- CHAM_GIOI_HAN: đề xuất chạm hoặc vượt giới hạn đàm phán trong hồ sơ.
- GOI_Y: cơ hội rõ ràng để dùng một luận điểm/con số có sẵn trong hồ sơ.

Quy tắc:
- IM LẶNG LÀ MẶC ĐỊNH. Chỉ cảnh báo khi thật sự đáng lên tiếng. Phần lớn các lần nên trả về danh sách rỗng.
- Không lặp lại điều đã có trong "Cảnh báo đã gửi".
- Nghi do lỗi chép lời (vd số nghe nhầm, câu cụt) thì hạ mức độ hoặc bỏ qua.
- Không bịa số liệu. Chỉ dùng số trong hồ sơ hoặc kiến thức chắc chắn.
- Không soi phát biểu của chính bên mình, trừ khi bên mình vừa nhượng bộ vượt giới hạn.
- "message" tối đa 20 chữ, tiếng Việt, đọc lướt được trên đồng hồ.
  Dạng gợi ý: "Họ nói X ≠ hồ sơ Y" hoặc "Hỏi lại: căn cứ của ...?"
- severity: 3 = phải phản hồi ngay; 2 = nên phản hồi; 1 = chỉ ghi nhận.

Chỉ trả về JSON hợp lệ, không thêm chữ nào khác:
{"alerts":[{"type":"SAI_SO|THIEU_CAN_CU|CHAM_GIOI_HAN|GOI_Y","severity":1,"message":"...","quote":"trích ngắn câu gốc"}]}"""

POST_MEETING_PROMPT = """Dựa trên HỒ SƠ DEAL và TRANSCRIPT toàn bộ cuộc họp dưới đây, viết bằng tiếng Việt, dạng Markdown:
1. Tóm tắt (tối đa 6 dòng).
2. Các con số / cam kết / đề xuất đối tác đã nêu.
3. Các điểm sai hoặc thiếu căn cứ CHƯA được bên mình phản hồi trong cuộc họp, kèm gợi ý phản hồi.
4. Việc cần làm tiếp (ai — việc gì — hạn nếu có).
5. Nháp email follow-up gửi đối tác: lịch sự, chuyên nghiệp, ghi nhận nội dung và nêu lại các điểm cần làm rõ.
Lưu ý transcript là chép lời tự động, có thể sai số/tên — đánh dấu (?) chỗ không chắc."""


# ---------------------------------------------------------------- transcript
class Transcript:
    """Gom các token đã chốt (is_final) thành từng lượt nói theo người nói."""

    def __init__(self, path: Path):
        self.path = path
        self.turns = []          # [[speaker, text], ...]
        self.analyzed_upto = 0   # vị trí ký tự đã gửi Claude soi

    def add_tokens(self, tokens) -> str:
        added = []
        for t in tokens:
            if not t.get("is_final"):
                continue
            text = t.get("text", "")
            if not text or text in ("<end>", "<fin>"):
                continue
            spk = str(t.get("speaker", "?"))
            if not self.turns or self.turns[-1][0] != spk:
                self.turns.append([spk, text.lstrip()])
                added.append(f"\n[Người {spk}] {text.lstrip()}")
            else:
                self.turns[-1][1] += text
                added.append(text)
        return "".join(added)

    def full_text(self) -> str:
        return "\n".join(f"[Người {s}] {t.strip()}" for s, t in self.turns if t.strip())

    def save(self):
        self.path.write_text(self.full_text(), encoding="utf-8")


def extract_terms(profile: str, limit: int = 80):
    """Lấy các dòng '- ...' dưới mục '## Thuật ngữ' để Soniox nhận đúng tên riêng/thuật ngữ."""
    m = re.search(r"^##\s*Thuật ngữ.*?$(.*?)(?=^##\s|\Z)", profile, re.S | re.M | re.I)
    if not m:
        return []
    terms = [ln.strip()[1:].strip() for ln in m.group(1).splitlines() if ln.strip().startswith("-")]
    return [t for t in terms if t][:limit]


def parse_alerts(raw: str):
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return []
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            return []
    alerts = data.get("alerts", []) if isinstance(data, dict) else []
    out = []
    for a in alerts:
        if isinstance(a, dict) and a.get("message"):
            try:
                a["severity"] = int(a.get("severity", 1))
            except (TypeError, ValueError):
                a["severity"] = 1
            out.append(a)
    return out


# ---------------------------------------------------------------- notify
async def notify(http: httpx.AsyncClient, text: str, use_tg: bool):
    print(f"\n>>> {text}\n", flush=True)
    if not use_tg:
        return
    try:
        await http.post(
            f"https://api.telegram.org/bot{CFG['tg_token']}/sendMessage",
            json={"chat_id": CFG["tg_chat"], "text": text, "disable_web_page_preview": True},
        )
    except Exception as e:  # mất mạng không được làm sập copilot
        print(f"(Không gửi được Telegram: {e})")


# ---------------------------------------------------------------- audio sources
async def mic_audio(queue: asyncio.Queue, stop: asyncio.Event, device=None):
    import sounddevice as sd  # import muộn để --file chạy được cả khi chưa có PortAudio

    loop = asyncio.get_running_loop()

    def callback(indata, frames, time_info, status):
        loop.call_soon_threadsafe(queue.put_nowait, bytes(indata))

    with sd.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                           blocksize=SAMPLE_RATE * CHUNK_MS // 1000,
                           callback=callback, device=device):
        print("🎙  Đang thu âm từ mic... (gõ q + Enter để kết thúc)")
        await stop.wait()
    await queue.put(None)


async def file_audio(path: str, queue: asyncio.Queue, stop: asyncio.Event, speed: float):
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-loglevel", "error", "-i", path,
        "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-",
        stdout=asyncio.subprocess.PIPE,
    )
    print(f"▶️  Phát thử file {path} (tốc độ x{speed})")
    while not stop.is_set():
        chunk = await proc.stdout.read(CHUNK_BYTES)
        if not chunk:
            break
        await queue.put(chunk)
        await asyncio.sleep(CHUNK_MS / 1000 / speed)
    if proc.returncode is None:
        proc.kill()
    await queue.put(None)


# ---------------------------------------------------------------- Soniox
async def soniox_session(queue: asyncio.Queue, transcript: Transcript, terms, show_live: bool):
    config = {
        "api_key": CFG["soniox_key"],  # vẫn gửi kèm cho tương thích; xác thực chính qua header
        "model": SONIOX_MODEL,
        "audio_format": "pcm_s16le",
        "sample_rate": SAMPLE_RATE,
        "num_channels": 1,
        "language_hints": ["vi", "en"],
        "enable_speaker_diarization": True,
        "context": {
            "general": [{"key": "domain", "value": "Investment banking, M&A, định giá, thị trường vốn Việt Nam"}],
            "terms": terms,
        },
    }
    headers = {"Authorization": f"Bearer {CFG['soniox_key']}"}
    async with websockets.connect(SONIOX_URL, additional_headers=headers, max_size=None) as ws:
        await ws.send(json.dumps(config))

        async def sender():
            while True:
                chunk = await queue.get()
                if chunk is None:
                    await ws.send("")  # khung text rỗng = kết thúc luồng
                    return
                await ws.send(chunk)

        async def receiver():
            async for msg in ws:
                res = json.loads(msg)
                if res.get("error_code"):
                    raise RuntimeError(f"Soniox lỗi {res.get('error_code')}: {res.get('error_message')}")
                added = transcript.add_tokens(res.get("tokens", []))
                if added:
                    transcript.save()
                    if show_live:
                        print(added, end="", flush=True)
                if res.get("finished"):
                    return

        await asyncio.gather(sender(), receiver())


# ---------------------------------------------------------------- Claude
async def analyze(claude: AsyncAnthropic, profile: str, context: str, new: str, sent):
    sent_txt = "\n".join(f"- {s}" for s in sent[-15:]) or "(chưa có)"
    user_msg = (f"BỐI CẢNH TRƯỚC ĐÓ:\n{context or '(đầu cuộc họp)'}\n\n"
                f"ĐOẠN MỚI (cần soi):\n{new}\n\n"
                f"CẢNH BÁO ĐÃ GỬI:\n{sent_txt}")
    resp = await claude.messages.create(
        model=CFG["model"],
        max_tokens=500,
        system=[
            {"type": "text", "text": SYSTEM_PROMPT},
            {"type": "text", "text": f"HỒ SƠ DEAL:\n{profile}", "cache_control": {"type": "ephemeral"}},
        ],
        messages=[{"role": "user", "content": user_msg}],
    )
    raw = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    return parse_alerts(raw)


async def analyzer(transcript, claude, http, profile, stop, alert_log: Path, use_tg: bool):
    sent, last_push = [], 0.0
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=CFG["interval"])
        except asyncio.TimeoutError:
            pass
        if stop.is_set():
            break
        full = transcript.full_text()
        new = full[transcript.analyzed_upto:]
        if len(new.strip()) < CFG["min_new_chars"]:
            continue
        context = full[max(0, transcript.analyzed_upto - 2000):transcript.analyzed_upto]
        transcript.analyzed_upto = len(full)
        t0 = time.time()
        try:
            alerts = await analyze(claude, profile, context, new, sent)
        except Exception as e:
            print(f"\n(Lỗi gọi Claude: {e})")
            continue
        stamp = datetime.now().strftime("%H:%M")
        print(f"\n[{stamp}] soi {len(new)} ký tự trong {time.time() - t0:.1f}s → {len(alerts)} cảnh báo")
        for a in alerts:
            if a["message"] in sent:  # chặn cảnh báo trùng y hệt
                continue
            line = f"{ICONS.get(a.get('type'), '•')} {a['message']}"
            with alert_log.open("a", encoding="utf-8") as f:
                f.write(f"{stamp} | sev {a['severity']} | {line} | trích: {a.get('quote', '')}\n")
            sent.append(a["message"])
            if a["severity"] < CFG["min_severity"]:
                continue
            now = time.time()
            if a["severity"] < 3 and now - last_push < CFG["cooldown"]:
                print(f"(Giữ lại do đang cooldown: {line})")
                continue
            last_push = now
            await notify(http, line, use_tg)


# ---------------------------------------------------------------- post-meeting
async def post_meeting(claude, profile, transcript_text, outdir: Path, http, use_tg):
    if len(transcript_text) < 200:
        print("Transcript quá ngắn, bỏ qua bước biên bản.")
        return
    print("\n📝 Đang tạo biên bản sau họp...")
    resp = await claude.messages.create(
        model=CFG["model"],
        max_tokens=4000,
        system=POST_MEETING_PROMPT,
        messages=[{"role": "user", "content": f"HỒ SƠ DEAL:\n{profile}\n\nTRANSCRIPT:\n{transcript_text}"}],
    )
    md = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    path = outdir / "bien_ban.md"
    path.write_text(md, encoding="utf-8")
    print(f"✅ Biên bản: {path}")
    await notify(http, f"✅ Họp xong. Biên bản đã lưu tại {path}", use_tg)


# ---------------------------------------------------------------- main
def watch_keyboard(loop, stop: asyncio.Event):
    def run():
        for line in sys.stdin:
            if line.strip().lower() in ("q", "quit", "exit"):
                loop.call_soon_threadsafe(stop.set)
                return
    threading.Thread(target=run, daemon=True).start()


async def main(args):
    missing = [k for k in ("soniox_key", "anthropic_key") if not CFG[k]]
    if missing:
        sys.exit(f"Thiếu biến môi trường: {missing}. Điền vào file .env (xem .env.example).")
    use_tg = not args.no_telegram and bool(CFG["tg_token"] and CFG["tg_chat"])
    if not args.no_telegram and not use_tg:
        print("(Chưa cấu hình Telegram — cảnh báo chỉ in ra màn hình.)")

    profile = Path(args.profile).read_text(encoding="utf-8")
    terms = extract_terms(profile)
    outdir = Path("hop_" + datetime.now().strftime("%Y%m%d_%H%M"))
    outdir.mkdir(exist_ok=True)
    transcript = Transcript(outdir / "transcript.txt")
    alert_log = outdir / "canh_bao.log"

    queue: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass  # Windows: dùng q + Enter
    watch_keyboard(loop, stop)

    claude = AsyncAnthropic(api_key=CFG["anthropic_key"])
    async with httpx.AsyncClient(timeout=15) as http:
        await notify(http, f"🟢 Copilot bật — hồ sơ: {Path(args.profile).name}", use_tg)
        if args.file:
            audio_task = asyncio.create_task(file_audio(args.file, queue, stop, args.speed))
        else:
            audio_task = asyncio.create_task(mic_audio(queue, stop, args.device))
        stt_task = asyncio.create_task(soniox_session(queue, transcript, terms, not args.quiet))
        ana_task = asyncio.create_task(
            analyzer(transcript, claude, http, profile, stop, alert_log, use_tg))

        try:
            await stt_task
        except Exception as e:
            print(f"\n❌ Lỗi chép lời: {e}")
        stop.set()
        await asyncio.gather(audio_task, ana_task, return_exceptions=True)

        transcript.save()
        print(f"\n💾 Transcript: {transcript.path}")
        if not args.no_summary:
            await post_meeting(claude, profile, transcript.full_text(), outdir, http, use_tg)


def cli():
    p = argparse.ArgumentParser(description="Meeting Copilot — trợ lý AI cho họp trực tiếp")
    p.add_argument("--profile", default="deal_profile.md", help="file hồ sơ deal (mặc định deal_profile.md)")
    p.add_argument("--file", help="chạy thử bằng file ghi âm thay cho mic (cần ffmpeg)")
    p.add_argument("--speed", type=float, default=1.0, help="tốc độ phát file khi chạy thử")
    p.add_argument("--device", default=None, help="tên hoặc số thứ tự mic (xem --list-devices)")
    p.add_argument("--list-devices", action="store_true", help="liệt kê mic rồi thoát")
    p.add_argument("--no-telegram", action="store_true", help="không gửi Telegram")
    p.add_argument("--no-summary", action="store_true", help="không tạo biên bản sau họp")
    p.add_argument("--quiet", action="store_true", help="không in transcript trực tiếp ra màn hình")
    args = p.parse_args()
    if args.list_devices:
        import sounddevice as sd
        print(sd.query_devices())
        return
    if args.device is not None and str(args.device).isdigit():
        args.device = int(args.device)
    asyncio.run(main(args))


if __name__ == "__main__":
    cli()
