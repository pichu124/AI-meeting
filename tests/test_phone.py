"""Chế độ điện thoại: máy chủ trên laptop + giao thức gửi âm thanh (điện thoại được giả lập bằng client Python)."""
import asyncio
import json
import struct
import threading
import time
import urllib.error
import urllib.request

import pytest

from conftest import FakeTranscriber, tone
from meeting_copilot.audio import BYTES_PER_SEC
from meeting_copilot.phone import FRAME_BYTES, PhoneServer, load_or_create_token, phone_url, tailscale_serve_command

TOKEN = "t" * 24


@pytest.fixture
def server():
    srv = PhoneServer(TOKEN, port=0, log=lambda m: None, silence_warn_sec=0.4)
    srv.start()
    fed, stop, warnings, gaps = bytearray(), threading.Event(), [], []
    srv.on_warning = warnings.append
    srv.on_gap = gaps.append
    t = threading.Thread(target=srv.run, args=(fed.extend, stop), daemon=True)
    t.start()
    yield srv, fed, stop, warnings, gaps
    stop.set()
    srv.close()


def frame(seq, gap_ms=0, pcm=None):
    return struct.pack("<II", seq, gap_ms) + (pcm if pcm is not None else tone(0.1))


class Phone:
    """Điện thoại giả: nối WebSocket, gửi hello, đọc tin."""

    def __init__(self, port, sid="phone-1", token=TOKEN):
        self.url = f"ws://127.0.0.1:{port}/ws?t={token}"
        self.sid = sid

    async def __aenter__(self):
        import websockets
        self.ws = await websockets.connect(self.url)
        await self.ws.send(json.dumps({"type": "hello", "sid": self.sid}))
        self.welcome = json.loads(await self.ws.recv())
        return self

    async def __aexit__(self, *exc):
        await self.ws.close()

    async def until(self, kind, timeout=3, **match):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            msg = json.loads(await asyncio.wait_for(self.ws.recv(), timeout=end - time.monotonic()))
            if msg["type"] == kind and all(msg.get(k) == v for k, v in match.items()):
                return msg
        raise TimeoutError(kind)


def wait_for(cond, timeout=3):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


# ------------------------------------------------------------------ mã truy cập, địa chỉ
def test_token_is_created_once_and_reused(tmp_path):
    path = tmp_path / ".phone_token"
    t1 = load_or_create_token("", path)
    assert len(t1) >= 16 and path.read_text().strip() == t1
    assert load_or_create_token("", path) == t1                  # cố định → lưu dấu trang được
    assert load_or_create_token("ma-tu-dat-trong-env-1234", path) == "ma-tu-dat-trong-env-1234"


def test_url_and_tailscale_command_use_separate_port():
    assert phone_url("abc", "laptop.tail1.ts.net") == "https://laptop.tail1.ts.net:8443/?t=abc"
    assert "<tên-laptop>" in phone_url("abc", None)
    assert tailscale_serve_command(8770) == "tailscale serve --bg --https=8443 http://127.0.0.1:8770"


def test_detects_funnel_exposing_our_local_port():
    from meeting_copilot.phone import DEFAULT_PORT, funnel_exposes_port
    # Đúng cấu hình gặp trên laptop: Funnel công khai cổng 443 → 127.0.0.1:8765 (của dự án khác)
    funnel = json.dumps({
        "TCP": {"443": {"HTTPS": True}},
        "Web": {"cfa-binhld-lt.tail8986f0.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}}}},
        "AllowFunnel": {"cfa-binhld-lt.tail8986f0.ts.net:443": True},
    })
    assert funnel_exposes_port(8765, funnel)
    assert not funnel_exposes_port(DEFAULT_PORT, funnel)               # cổng mặc định mới không đụng
    private = json.dumps({
        "Web": {"cfa-binhld-lt.tail8986f0.ts.net:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8770"}}}},
        "AllowFunnel": {"cfa-binhld-lt.tail8986f0.ts.net:443": True},
    })
    assert not funnel_exposes_port(8770, private)                       # serve riêng tư trên 8443: ổn
    assert not funnel_exposes_port(8770, "không phải json")
    assert DEFAULT_PORT != 8765


def test_server_listens_only_on_localhost(server):
    srv = server[0]
    assert srv.host == "127.0.0.1"


# ------------------------------------------------------------------ HTTP
def test_page_requires_token(server):
    srv = server[0]
    with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/?t={TOKEN}") as r:
        body = r.read().decode()
        assert r.status == 200 and "Meeting Copilot" in body and "AudioWorkletProcessor" in body
        assert r.headers["Content-Type"].startswith("text/html") and r.headers["Referrer-Policy"] == "no-referrer"
    for bad in ("/?t=sai", "/", "/ws?t=sai"):
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"http://127.0.0.1:{srv.port}{bad}")
        assert e.value.code == 403


def test_websocket_rejects_wrong_token(server):
    import websockets
    srv = server[0]

    async def go():
        with pytest.raises(websockets.exceptions.InvalidStatus):
            await websockets.connect(f"ws://127.0.0.1:{srv.port}/ws?t=sai")
    asyncio.run(go())


# ------------------------------------------------------------------ giao thức âm thanh
def test_frames_are_fed_in_order_acked_and_duplicates_ignored(server):
    srv, fed, *_ = server

    async def go():
        async with Phone(srv.port) as ph:
            assert ph.welcome["type"] == "welcome" and ph.welcome["expect"] == 0
            for i in range(10):
                await ph.ws.send(frame(i))
            ack = await ph.until("ack")
            assert ack["upto"] == 10
            await ph.ws.send(frame(5))                        # gửi lại khung cũ → bỏ qua
            await ph.ws.send(json.dumps({"type": "ping"}))
            await ph.until("ack", upto=10)
    asyncio.run(go())
    assert len(fed) == 10 * FRAME_BYTES


def test_reconnect_resumes_from_last_received_frame(server):
    srv, fed, *_ = server

    async def go():
        async with Phone(srv.port) as ph:
            for i in range(7):
                await ph.ws.send(frame(i))
            await ph.ws.send(json.dumps({"type": "ping"}))
            await ph.until("ack")
        async with Phone(srv.port) as ph:                   # mất mạng rồi nối lại, cùng trang
            assert ph.welcome["expect"] == 7
            for i in range(5, 12):                            # gửi bù cả phần chưa chắc đã tới
                await ph.ws.send(frame(i))
            await ph.ws.send(json.dumps({"type": "ping"}))
            await ph.until("ack", upto=12)
    asyncio.run(go())
    assert len(fed) == 12 * FRAME_BYTES                       # không trùng, không thiếu


def test_reloaded_page_starts_new_sequence(server):
    srv, fed, *_ = server

    async def go():
        async with Phone(srv.port, sid="trang-1") as ph:
            await ph.ws.send(frame(0)); await ph.ws.send(frame(1))
            await ph.ws.send(json.dumps({"type": "ping"})); await ph.until("ack")
        async with Phone(srv.port, sid="trang-2") as ph:     # tải lại trang → seq đếm lại từ 0
            assert ph.welcome["expect"] == 0
            await ph.ws.send(frame(0))
            await ph.ws.send(json.dumps({"type": "ping"})); await ph.until("ack")
    asyncio.run(go())
    assert len(fed) == 3 * FRAME_BYTES


def test_screen_off_gap_inserts_silence_and_is_reported(server):
    srv, fed, stop, warnings, gaps = server

    async def go():
        async with Phone(srv.port) as ph:
            await ph.ws.send(frame(0))
            await ph.ws.send(frame(1, gap_ms=3000))           # mic dừng 3 giây (tắt màn hình)
            await ph.ws.send(json.dumps({"type": "ping"})); await ph.until("ack")
    asyncio.run(go())
    assert len(fed) == 2 * FRAME_BYTES + 3 * BYTES_PER_SEC    # mốc thời gian khớp giờ thật
    assert fed[FRAME_BYTES: FRAME_BYTES + 3 * BYTES_PER_SEC] == b"\x00" * (3 * BYTES_PER_SEC)
    assert wait_for(lambda: len(gaps) == 1)
    assert gaps[0].start_sec == pytest.approx(0.1) and gaps[0].seconds == pytest.approx(3.0)
    assert "tắt màn hình" in gaps[0].label and "00:00–00:03" in gaps[0].label


def test_dropped_frames_from_full_buffer_become_a_gap(server):
    srv, fed, stop, warnings, gaps = server

    async def go():
        async with Phone(srv.port) as ph:
            await ph.ws.send(frame(0))
            await ph.ws.send(frame(25))                       # điện thoại đã bỏ khung 1–24 (2,4 giây)
            await ph.ws.send(json.dumps({"type": "ping"}))
            await ph.until("ack", upto=26)
    asyncio.run(go())
    assert wait_for(lambda: len(gaps) == 1) and "bộ đệm đầy" in gaps[0].reason
    assert len(fed) == 2 * FRAME_BYTES + 24 * FRAME_BYTES


def test_silence_watchdog_warns_once_then_reports_recovery(server):
    srv, fed, stop, warnings, gaps = server

    async def go():
        async with Phone(srv.port) as ph:
            await ph.ws.send(frame(0))
            await asyncio.sleep(1.3)                          # > silence_warn_sec, kiểm tra mỗi 0,5 giây
            await ph.ws.send(frame(1))
            await ph.ws.send(json.dumps({"type": "ping"})); await ph.until("ack")
    asyncio.run(go())
    assert wait_for(lambda: len(warnings) == 2)
    assert "Không nhận được âm thanh" in warnings[0] and "tắt màn hình" in warnings[0]
    assert "Đã nhận lại" in warnings[1]


def test_stop_button_ends_meeting(server):
    srv, fed, stop, *_ = server

    async def go():
        async with Phone(srv.port) as ph:
            await ph.ws.send(json.dumps({"type": "stop"}))
            await ph.until("ack")
    asyncio.run(go())
    assert stop.wait(2)


def test_alerts_reach_phone_and_are_replayed_after_reconnect(server):
    srv = server[0]

    async def go():
        async with Phone(srv.port) as ph:
            srv.broadcast("alert", "🛑 Pre-money 35tr vượt trần 28tr")
            assert (await ph.until("alert"))["text"] == "🛑 Pre-money 35tr vượt trần 28tr"
            srv.broadcast("line", "[00:30] lời chép")
            assert (await ph.until("line"))["text"] == "[00:30] lời chép"
        async with Phone(srv.port) as ph:                   # mở lại trang vẫn thấy cảnh báo cũ
            assert (await ph.until("alert"))["text"].startswith("🛑")
    asyncio.run(go())


def test_broadcast_can_mark_line_as_replacement(server):
    srv = server[0]

    async def go():
        async with Phone(srv.port) as ph:
            srv.broadcast("line", "[00:01] [Người 1] Xin chào các anh", replace=True)
            msg = await ph.until("line")
            assert msg["replace"] is True and msg["text"].endswith("các anh")
    asyncio.run(go())


def test_new_phone_connection_replaces_old_one(server):
    import websockets
    srv = server[0]

    async def go():
        async with Phone(srv.port, sid="a") as old:
            async with Phone(srv.port, sid="b"):
                with pytest.raises(websockets.exceptions.ConnectionClosed) as e:
                    for _ in range(5):
                        await asyncio.wait_for(old.ws.recv(), timeout=2)
                assert e.value.rcvd.code == 4000
    asyncio.run(go())


# ------------------------------------------------------------------ toàn luồng: điện thoại → chép lời → Claude
def test_full_meeting_from_phone(tmp_path):
    from meeting_copilot.claude_cli import ClaudeResult
    import meeting_copilot.session as session_mod
    from meeting_copilot.config import Settings
    from meeting_copilot.session import run_meeting
    from meeting_copilot.stt import SttSpec

    class FakeClaude:
        def resolve_binary(self): return "claude"
        def close(self): pass

        def ask(self, system_prompt, user_text, timeout=None, tools=()):
            if "IM LẶNG LÀ MẶC ĐỊNH" in system_prompt:
                return ClaudeResult('{"alerts":[{"type":"CHAM_GIOI_HAN","severity":3,"message":"Pre-money 35tr vượt trần"}],'
                                    '"note":"Đối tác nêu định giá."}', 1.0)
            return ClaudeResult("# Biên bản", 1.0)

    profile = tmp_path / "deal.md"
    profile.write_text("## Giới hạn\n- tối đa 28tr\n## Thuật ngữ\n- Kalapa\n", encoding="utf-8")
    srv = PhoneServer(TOKEN, port=0, log=lambda m: None)
    srv.start()
    script = ["pre-money valuation là 35 triệu đúng không anh " * 3, "đúng rồi 35 triệu " * 5]
    orig = session_mod.make_transcriber
    session_mod.make_transcriber = lambda *a, **k: FakeTranscriber(script=script, chunk_sec=2, overlap_sec=0)
    received = []
    try:
        async def phone_side():
            async with Phone(srv.port) as ph:
                for i in range(40):                           # 4 giây âm thanh
                    await ph.ws.send(frame(i))
                await asyncio.sleep(0.5)
                await ph.ws.send(json.dumps({"type": "stop"}))
                try:
                    while True:
                        received.append(json.loads(await asyncio.wait_for(ph.ws.recv(), timeout=10)))
                        if received[-1]["type"] == "ended":
                            break
                except Exception:
                    pass

        t = threading.Thread(target=lambda: (time.sleep(0.5), asyncio.run(phone_side())), daemon=True)
        t.start()
        outdir = run_meeting(Settings(chunk_sec=2, analyze_every_sec=15, min_new_chars=10), SttSpec("groq", "w"),
                             profile_path=str(profile), use_telegram=False, quiet=True, base_dir=tmp_path,
                             claude=FakeClaude(), watch_keyboard=False, show_notes=True, phone=srv)
        t.join(10)
    finally:
        session_mod.make_transcriber = orig
    text = (outdir / "transcript.txt").read_text(encoding="utf-8")
    assert "35 triệu" in text
    assert (outdir / "bien_ban.md").exists()
    kinds = [m["type"] for m in received]
    assert "line" in kinds and kinds[-1] == "ended"
    assert any(m["type"] == "alert" and "Họp xong" in m["text"] for m in received)
    # Họp ngắn hơn một nhịp soi: khi bấm Kết thúc, Claude vẫn soi nốt và cảnh báo về tới điện thoại.
    assert any(m["type"] == "alert" and "Pre-money 35tr" in m["text"] for m in received)
    assert any(m["type"] == "note" for m in received)
