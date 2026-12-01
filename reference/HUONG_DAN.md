# Meeting Copilot — Hướng dẫn cài đặt & sử dụng

Trợ lý AI cho **họp trực tiếp**. Laptop nghe cuộc họp, chép lời tiếng Việt/Anh, đối chiếu với hồ sơ deal của anh,
và gửi cảnh báo ngắn qua Telegram (điện thoại/đồng hồ rung) khi đối tác nêu số liệu sai, luận điểm thiếu căn cứ,
hoặc đề xuất chạm giới hạn đàm phán. Họp xong tự tạo biên bản + nháp email follow-up.

```
Mic laptop → Soniox (chép lời realtime) → Claude (soi luận điểm) → Telegram (rung)
```

## 1. Cài đặt (làm 1 lần, ~15 phút)

1. **Python 3.10+** và **ffmpeg** (ffmpeg chỉ cần cho chế độ chạy thử bằng file).
   - Mac: `brew install python ffmpeg portaudio`
   - Windows: cài Python từ python.org; ffmpeg qua `winget install ffmpeg`
2. Trong thư mục `meeting-copilot`:
   ```bash
   python -m venv .venv
   source .venv/bin/activate        # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. **Lấy khóa API**, đổi tên `.env.example` thành `.env` rồi điền:
   - `SONIOX_API_KEY`: đăng ký tại console.soniox.com
   - `ANTHROPIC_API_KEY`: console.anthropic.com → API Keys
   - `TELEGRAM_BOT_TOKEN`: trong Telegram, nhắn **@BotFather** → `/newbot` → đặt tên → nhận token
   - `TELEGRAM_CHAT_ID`: nhắn một tin bất kỳ cho bot vừa tạo, rồi mở trình duyệt:
     `https://api.telegram.org/bot<TOKEN>/getUpdates` → tìm `"chat":{"id": ...}`
4. **Đồng hồ rung**: bật thông báo của Telegram trên app đồng hồ (Garmin Connect / Apple Watch).
   Nên đặt cho bot một âm/kiểu rung riêng để phân biệt.

## 2. Trước mỗi cuộc họp

Sửa `deal_profile.md` (file mẫu đã có sẵn cấu trúc): số liệu chuẩn kèm nguồn, luận điểm của mình,
luận điểm đối tác hay dùng, **giới hạn đàm phán**, và **thuật ngữ / tên riêng** để máy chép lời nhận đúng.
Có thể tạo nhiều hồ sơ, rồi chọn bằng `--profile ten_file.md`.

## 3. Chạy

```bash
# Chạy thử bằng một file ghi âm cũ (nên làm trước lần đầu dùng thật)
python meeting_copilot.py --file cuoc_hop_cu.m4a --speed 2

# Họp thật
python meeting_copilot.py --profile deal_abc.md --quiet

# Kết thúc: gõ  q  rồi Enter  → lưu transcript + tạo biên bản
```

Kết quả nằm trong thư mục `hop_YYYYMMDD_HHMM/`:
- `transcript.txt`: lời thoại, tách theo người nói
- `canh_bao.log`: mọi cảnh báo, kể cả loại không gửi đi
- `bien_ban.md`: tóm tắt, cam kết của đối tác, các điểm chưa phản hồi, việc cần làm, nháp email

Tùy chọn khác: `--list-devices` (xem danh sách mic), `--device 2` (chọn mic), `--no-telegram`, `--no-summary`.

## 4. Chỉnh độ nhạy (trong `.env`)

| Biến | Mặc định | Tác dụng |
|---|---|---|
| `MIN_SEVERITY` | 2 | 3 = chỉ rung khi khẩn; 1 = rung cả gợi ý nhỏ |
| `ALERT_COOLDOWN_SEC` | 60 | Khoảng nghỉ giữa 2 lần rung (mức 3 luôn được gửi) |
| `ANALYZE_EVERY_SEC` | 40 | Bao lâu soi một lần. Giảm xuống thì nhanh hơn nhưng tốn phí hơn |
| `CLAUDE_MODEL` | claude-sonnet-5-5 | Đổi sang `claude-haiku-5-5` nếu muốn phản hồi nhanh hơn |

Thời gian từ lúc đối tác nói đến khi đồng hồ rung thường **30–60 giây**, tức khoảng 1 nhịp hội thoại,
vẫn đủ để anh quay lại điểm đó.

## 5. Mẹo dùng thực tế

- Đặt laptop giữa bàn, hoặc cắm **mic đa hướng nhỏ (mic hội nghị USB)**. Âm thanh rõ là yếu tố quan trọng nhất.
- Chạy thử 1–2 cuộc họp nội bộ trước để chỉnh `MIN_SEVERITY` cho vừa, tránh bị rung liên tục.
- Cảnh báo chỉ là **gợi ý**. Kiểm tra lại số liệu trước khi dùng để phản bác, vì máy có thể nghe nhầm số.
- Mạng yếu: mang theo điện thoại phát wifi.

## 6. Lưu ý bảo mật & pháp lý

- **Xin phép đối tác** trước khi ghi âm.
- Âm thanh và hồ sơ deal được gửi qua Soniox (chép lời) và Anthropic (phân tích). Hãy kiểm tra với
  bộ phận compliance trước khi dùng cho thông tin nội bộ / thông tin chưa công bố.
- Không đưa file `.env` (chứa khóa API) cho người khác.

## 7. Ghi chú kỹ thuật

- Đây là bản mẫu, mới chỉ được kiểm thử với server giả lập, **chưa chạy với Soniox/Anthropic thật**.
  Nếu lần chạy đầu báo lỗi xác thực Soniox, gửi nguyên thông báo lỗi để chỉnh lại.
- Soniox: model `stt-rt-v6` (đổi được bằng biến `SONIOX_MODEL`), gợi ý ngôn ngữ Việt + Anh, có tách người nói.
