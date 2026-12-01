# Meeting Copilot

Trợ lý AI cho họp trực tiếp với đối tác: laptop nghe cuộc họp, chép lời tiếng Việt, đối chiếu với hồ sơ deal và gửi
cảnh báo ngắn qua Telegram; họp xong tạo biên bản và nháp email follow-up.

- **Chép lời:** Groq Whisper (mặc định, miễn phí), Gemini, hoặc Soniox (trả phí).
- **Phân tích:** chỉ Claude, qua `claude -p` (gói Claude đang dùng, không cần API key).

Xem **[HUONG_DAN.md](HUONG_DAN.md)** để cài đặt và sử dụng.

```bash
python -m meeting_copilot run --file ghi_am.m4a --no-telegram
```

```bash
python -m meeting_copilot compare --file ghi_am.m4a --stt groq,gemini-3.5-transcribe,gemini-3.8-flash
```

Chỉ mang điện thoại vào phòng họp (laptop ở nhà/văn phòng, kết nối qua Tailscale):

```bash
python -m meeting_copilot run --phone --profile deal_abc.md --notes
```

> Không đưa `.env`, hồ sơ deal, transcript hay file ghi âm lên Git — `.gitignore` đã chặn sẵn.
