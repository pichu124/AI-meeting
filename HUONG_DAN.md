# Meeting Copilot — Hướng dẫn cài đặt & sử dụng

Trợ lý AI cho **họp trực tiếp** với đối tác. Laptop tự nghe cuộc họp, chép lời tiếng Việt (lẫn tiếng Anh và thuật
ngữ tài chính), đối chiếu với hồ sơ deal anh chuẩn bị trước, và gửi cảnh báo ngắn qua Telegram (điện thoại / đồng hồ
rung) khi đối tác nêu số liệu sai, luận điểm thiếu căn cứ, đề xuất chạm giới hạn đàm phán, hoặc khi có cơ hội dùng luận
điểm của mình. Họp xong: lưu transcript, tạo biên bản và nháp email follow-up.

```
Mic laptop (16 kHz mono)
  → cắt đoạn 30 giây (chồng lấn 1,5 giây)
  → CHÉP LỜI:   groq (mặc định, free) | gemini (free để thử / paid để họp thật) | soniox (trả phí)
  → transcript tích lũy
  → PHÂN TÍCH:  chỉ Claude — mỗi 60 giây gọi `claude -p` với hồ sơ deal + bối cảnh + đoạn mới
  → cảnh báo → lọc (mức độ, trùng, khoảng nghỉ) → Telegram
  → gõ q + Enter: lưu transcript + Claude viết biên bản
```

**Nguyên tắc:** chỉ Claude phân tích (qua Claude Code headless, dùng gói Claude anh đang có, **không cần Anthropic API
key**). Groq / Gemini / Soniox chỉ làm một việc là chép lời. Không có model AI nào chạy trên máy.

---

## 1. Cài đặt (làm một lần trên mỗi máy, khoảng 15 phút)

### Mac

```bash
brew install python ffmpeg portaudio
```

```bash
python3 -m venv .venv
```

```bash
source .venv/bin/activate
```

```bash
pip install -r requirements.txt
```

### Windows (PowerShell)

Cài Python 3.10 trở lên từ python.org (tick "Add python.exe to PATH"), rồi chạy các lệnh dưới đây. Chỉ gõ phần lệnh,
không gõ dấu nhắc `PS D:\...>` ở đầu dòng.

```bash
winget install --id Gyan.FFmpeg -e
```

```bash
py -m venv .venv
```

```bash
.\.venv\Scripts\Activate.ps1
```

Phải có `.\` ở đầu. Thành công thì đầu dòng lệnh hiện `(.venv)`. Nếu báo "running scripts is disabled", chạy
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, gõ `Y`, rồi chạy lại lệnh trên.

```bash
pip install -r requirements.txt
```

Đóng rồi mở lại PowerShell sau khi cài ffmpeg để lệnh `ffmpeg` có hiệu lực. ffmpeg chỉ cần cho chế độ chạy thử bằng
file (`run --file`) và lệnh `compare`; họp thật thu từ mic thì không cần.

### Claude Code (bắt buộc — đây là khâu phân tích)

1. Cài Claude Code theo hướng dẫn chính thức: https://code.claude.com/docs
2. Mở terminal, chạy `claude` một lần và **đăng nhập bằng gói Claude** anh đang dùng (không chọn đăng nhập bằng API key).
3. Kiểm tra chế độ headless:

```bash
claude -p "Trả lời đúng một từ: xong"
```

Nếu máy có biến môi trường `ANTHROPIC_API_KEY`, chương trình tự gỡ biến đó khi gọi Claude, để chắc chắn dùng gói đang
đăng nhập chứ không tính tiền API.

### Cấu hình riêng từng máy

```bash
cp .env.example .env
```

```bash
cp deal_profile.example.md deal_profile.md
```

(Windows dùng `copy` thay cho `cp`.) Mở `.env` điền khóa theo mục 2. Mỗi máy (desktop, laptop) có một file `.env`
riêng; file này không bao giờ lên Git.

---

## 2. Lấy khóa

### Groq (mặc định, miễn phí)

1. Đăng ký tại https://console.groq.com → **API Keys** → **Create API Key** → dán vào `GROQ_API_KEY`.
2. **Bật Zero Data Retention:** vào **Settings → Data Controls** (https://console.groq.com/settings/data-controls) →
   bật **Zero Data Retention**. Theo tài liệu Groq, mặc định họ không lưu dữ liệu suy luận, nhưng có thể tạm ghi lại
   tới 30 ngày để xử lý sự cố / điều tra lạm dụng; bật ZDR là tắt luôn việc lưu này. Mọi tài khoản đều bật được.
3. Hạn mức gói free cho Whisper (tài liệu Groq, 12/2026): **20 lượt/phút, 2.000 lượt/ngày, 7.200 giây âm thanh/giờ,
   28.800 giây/ngày (tức khoảng 8 giờ họp mỗi ngày)**, file tối đa 25 MB, mỗi lượt tính tối thiểu 10 giây.
   Xem hạn mức thật của tài khoản tại https://console.groq.com/settings/limits.

### Gemini

1. Vào https://aistudio.google.com/api-keys → **Create API key** → dán vào `GEMINI_API_KEY`.
2. Chọn model bằng `GEMINI_STT_MODEL` (chưa có mặc định — xem mục 3 và chạy `compare` để chọn).
3. **`GEMINI_TIER=free`** (mặc định): theo điều khoản Gemini API, với gói miễn phí Google **có thể dùng âm thanh và
   lời chép để cải thiện sản phẩm, và người kiểm duyệt có thể đọc dữ liệu**. Chỉ dùng để thử nghiệm với nội dung
   không nhạy cảm. Chương trình in cảnh báo mỗi lần chạy; với họp thật (`run` thu từ mic) phải gõ `y` mới chạy tiếp.
4. **Chuyển sang `paid` để họp thật:** tại https://aistudio.google.com/api-keys (hoặc trang **Projects**), tìm dự án
   đang ở Free Tier → bấm **Set up billing** ở cột *Billing Tier* → chọn hoặc tạo tài khoản thanh toán → nạp trước tối
   thiểu 5 USD (hoặc chọn trả sau nếu được hỏi). Khi dự án đã gắn Cloud Billing, dữ liệu được xử lý theo điều khoản trả
   phí: **Google không dùng prompt và phản hồi để cải thiện sản phẩm**. Sau đó đặt `GEMINI_TIER=paid` trong `.env`.
   Lưu ý: ngay cả gói trả phí, Google vẫn ghi log trong thời gian giới hạn để phát hiện vi phạm chính sách.
5. Chương trình gửi âm thanh **inline** (không upload lên Files API) và đặt `store=false`, để Google không lưu phiên
   tương tác (mặc định Interactions API lưu 1 ngày ở gói free, 55 ngày ở gói paid).
6. Hạn mức gói free: xem tại https://aistudio.google.com/rate-limit. Đo thực tế 12/2026: **`gemini-3.8-flash` gói
   free chỉ cho 20 lượt gọi mỗi ngày** — tức khoảng 10 phút âm thanh, chỉ đủ chạy `compare` một file ngắn — và hay báo
   quá tải (503). **`gemini-3.5-transcribe` gói free chỉ cho 25 lượt gọi mỗi ngày.** Mỗi lượt là một đoạn
   `CHUNK_SEC` giây, nên muốn dùng gói free được lâu hơn thì tăng `CHUNK_SEC` (xem mục 6):

   | `CHUNK_SEC` | Âm thanh mỗi ngày (25 lượt) | Cảnh báo trong họp đến chậm khoảng |
   |---|---|---|
   | 30 (mặc định) | 12 phút | 1–2 phút |
   | 120 | 50 phút | 3–4 phút |
   | 300 (tối đa) | khoảng 2 giờ | 6–7 phút |

   Dù còn lượt, gói free vẫn chỉ nên dùng cho họp nội bộ không nhạy cảm (xem điểm 3).

### Soniox (tùy chọn, trả phí)

Đăng ký tại https://console.soniox.com → tạo API key → dán vào `SONIOX_API_KEY`. Dùng khi cần chép lời dạng luồng
liên tục và tách người nói ổn định.

### Telegram bot

1. Trong Telegram, nhắn **@BotFather** → `/newbot` → đặt tên → nhận token → dán vào `TELEGRAM_BOT_TOKEN`.
2. Nhắn một tin bất kỳ cho bot vừa tạo, rồi mở trình duyệt: `https://api.telegram.org/bot<TOKEN>/getUpdates` → tìm
   `"chat":{"id": ...}` → dán số đó vào `TELEGRAM_CHAT_ID`.
3. **Đồng hồ rung:** bật thông báo Telegram trên app đồng hồ (Garmin Connect / Apple Watch). Nên đặt cho bot một kiểu
   rung riêng để phân biệt.

---

## 3. So sánh các khâu chép lời

| | **Groq** (mặc định) | **Gemini 3.5 Transcribe** | **Gemini 3.8 Flash** | **Soniox** |
|---|---|---|---|---|
| Giá trị `--stt` | `groq` | `gemini-3.5-transcribe` | `gemini-3.8-flash` | `soniox` |
| Chi phí | Miễn phí (trong hạn mức) | Free để thử; paid khoảng 0,005 USD/phút (~0,3 USD/giờ) | Free chỉ 20 lượt/ngày (~10 phút âm thanh); paid tính theo token (âm thanh 32 token/giây), dưới 1 USD/giờ | Trả phí (xem bảng giá Soniox) |
| Tốc độ (đo trên file 68 giây) | 0,6 giây mỗi đoạn 30 giây | 0,9 giây mỗi đoạn | Chưa đo được (hết hạn mức free, model báo quá tải) | Chưa đo |
| Bảo mật | Bật Zero Data Retention là không lưu | **Free: Google có thể dùng dữ liệu, có người đọc.** Paid: không dùng để cải thiện sản phẩm | Như cột bên trái | Theo điều khoản Soniox — kiểm tra trước khi dùng |
| Cách chép | Từng đoạn 30 giây | Từng đoạn 30 giây | Từng đoạn 30 giây | Luồng liên tục, chữ ra gần như tức thì |
| Thuật ngữ từ hồ sơ | Có, nhưng **tối đa 224 token** (khoảng 30 thuật ngữ) | Có, tới 1.000 thuật ngữ | Có, đưa vào prompt | Có (`context.terms`) |
| Tách người nói | Không | Không (API không cho bật cùng lúc với thuật ngữ) | Có nhãn `[Người A]`/`[Người B]` theo từng đoạn, có thể không nhất quán giữa các đoạn | Có, ổn định nhất |
| Đánh dấu chỗ nghe không rõ | Không | Không | Có: `[không rõ]` | Không |
| Chất lượng tiếng Việt (thử trên 5 phút ghi âm họp thật, 12/2026) | **Không ổn định**: mỗi lần chạy một khác, có lần mất khoảng 40% nội dung (cả đoạn có số liệu định giá); còn chữ bịa ở đoạn im lặng; nghe sai tên riêng khi hồ sơ chưa có thuật ngữ | **Tốt nhất**: đủ nội dung và số liệu, đúng tên riêng và thuật ngữ tiếng Anh; chép cả từ đệm ("cái cái cái") | Chưa đo được (hết hạn mức free) | Chưa đo |

**Kết luận sau khi thử:** họp thật nên dùng `gemini-3.5-transcribe` gói **paid** (khoảng 0,3 USD/giờ). Groq vẫn là
mặc định miễn phí, dùng tốt cho thử nghiệm nhưng có thể bỏ sót đoạn — và Claude không soi được phần bị sót.

Giá Gemini lấy từ trang giá của Google tại thời điểm viết (12/2026) và có thể đổi; kiểm tra lại tại
https://ai.google.dev/gemini-api/docs/pricing.

**Cách chọn:** thu một đoạn họp nội bộ 3–5 phút (không nhạy cảm), rồi chạy:

```bash
python -m meeting_copilot compare --file hop_thu.m4a --stt groq,gemini-3.5-transcribe,gemini-3.8-flash
```

Mở `compare.md`: các transcript nằm cạnh nhau theo từng đoạn 30 giây, kèm thời gian xử lý. Với gói free, giữ file
dưới 5 phút để không chạm giới hạn 20 lượt/ngày của `gemini-3.8-flash`; khâu nào lỗi thì báo cáo ghi rõ lý do, các
khâu còn lại vẫn có kết quả. Thêm `,soniox` vào `--stt`
nếu có khóa Soniox. Chọn xong thì đặt `STT_PROVIDER` (và `GEMINI_STT_MODEL` nếu dùng Gemini) trong `.env`.

---

## 4. Trước mỗi cuộc họp: hồ sơ deal

Sửa `deal_profile.md` (giữ nguyên các mục như file mẫu): bối cảnh, **số liệu chuẩn kèm nguồn**, luận điểm của mình,
luận điểm đối tác hay dùng và cách phản bác, **giới hạn đàm phán**, và **thuật ngữ / tên riêng**. Càng cụ thể, Claude
soi càng chuẩn; 1–2 trang là đủ. Có thể tạo nhiều hồ sơ (`deal_abc.md`, `deal_xyz.md`) và chọn bằng `--profile`.

**Mục `## Thuật ngữ` — xếp thuật ngữ quan trọng nhất lên đầu.** Groq chỉ nhận prompt tối đa 224 token, nên chương
trình lấy thuật ngữ theo thứ tự từ trên xuống cho tới khi đủ giới hạn (khoảng 30 thuật ngữ tiếng Việt), phần còn lại
bị bỏ và chương trình in cảnh báo nêu rõ bỏ những thuật ngữ nào. Gemini và Soniox nhận được toàn bộ danh sách.

Các file `deal_*.md` (trừ file mẫu) đã nằm trong `.gitignore`, không bao giờ lên Git.

### Tra cứu thông tin công khai về đối tác (lệnh `prepare`)

Trước cuộc họp, cho Claude tra web về đối tác và ghi kết quả vào hồ sơ:

```bash
python -m meeting_copilot prepare --company "Tên đối tác" --profile deal_abc.md
```

- Claude tìm: mô hình kinh doanh, pháp nhân, lãnh đạo, các vòng gọi vốn, số liệu đã công bố, khách hàng, đối thủ, tin
  12 tháng gần nhất, rủi ro pháp lý — **mỗi dữ kiện kèm link nguồn**, và ghi rõ những gì không tìm thấy hoặc các nguồn
  mâu thuẫn nhau. Mất khoảng 30 giây – 3 phút.
- Kết quả hiện lên màn hình; gõ `y` thì được ghi thành mục `## Thông tin công khai` trong hồ sơ (chạy lại thì thay
  mục cũ, các mục khác giữ nguyên). Chưa có file hồ sơ thì chương trình tạo khung mới.
- Cuối mục có dòng "Thuật ngữ gợi ý" (tên người, tổ chức...): chép những tên cần thiết sang `## Thuật ngữ`.
- Trong lúc họp, Claude đối chiếu lời đối tác với mục này như mọi phần khác của hồ sơ — không tra web lúc họp, nên
  vẫn nhanh và không gửi nội dung cuộc họp ra ngoài.
- `--topic "..."` để gợi ý chủ đề cần chú ý (chỉ ghi thông tin công khai). Ở bước này **chỉ tên đối tác và chủ đề**
  được gửi cho Claude; hồ sơ deal không được gửi, nên câu tìm kiếm không thể chứa số liệu của bên mình.
- **Kiểm tra lại các nguồn trước khi dùng để phản bác** — trang tổng hợp (Crunchbase, Tracxn...) có thể thiếu hoặc cũ.

---

## 5. Chạy

```bash
python -m meeting_copilot run --file cuoc_hop_cu.m4a --speed 2 --no-telegram
```

Chạy thử toàn luồng bằng một file ghi âm cũ (nên làm trước lần đầu dùng thật). `--speed 2` phát nhanh gấp đôi.

```bash
python -m meeting_copilot run --profile deal_abc.md --quiet
```

Họp thật, thu từ mic. **Kết thúc: gõ `q` rồi Enter** → chép nốt phần cuối, lưu transcript, Claude viết biên bản.
Bấm Ctrl+C cũng lưu được transcript (bấm lần hai để bỏ qua biên bản).

| Cờ | Tác dụng |
|---|---|
| `--profile ten_file.md` | Chọn hồ sơ deal (mặc định `deal_profile.md`) |
| `--stt ...` | Ghi đè khâu chép lời cho lần chạy này: `groq`, `gemini`, `soniox`, `gemini-3.5-transcribe`, `gemini-3.8-flash`, `whisper-large-v3-turbo` |
| `--file ghi_am.m4a` | Chạy thử bằng file thay cho mic (cần ffmpeg) |
| `--speed 2` | Tốc độ phát file khi chạy thử |
| `--phone` | Nhận âm thanh từ **điện thoại** qua Tailscale thay cho mic laptop (xem mục 5b). `--port` đổi cổng nội bộ (mặc định 8770) |
| `--list-devices` | Xem danh sách mic |
| `--device 2` | Chọn mic theo số thứ tự hoặc tên |
| `--no-telegram` | Chỉ in cảnh báo ra màn hình |
| `--no-summary` | Không tạo biên bản |
| `--quiet` | Không in transcript trực tiếp ra màn hình |
| `--verify` | Khi viết biên bản, cho Claude **tra web kiểm chứng** tối đa 5 khẳng định công khai quan trọng của đối tác (số liệu thị trường, gọi vốn, đối thủ, quy định...). Thêm mục 6 vào `bien_ban.md`: ✅ khớp / ❌ không khớp / ❓ không tìm thấy, kèm link. Biên bản lâu hơn vài phút. Đặt `VERIFY_PUBLIC=1` trong `.env` để luôn bật |
| `--notes` | Sau **mỗi** lượt soi, in nhận xét ngắn của Claude lên màn hình (`💭 Claude: ...`), kể cả khi không có cảnh báo. Không gửi Telegram. Đặt `SHOW_NOTES=1` trong `.env` để luôn bật |

### Kết quả

Mỗi phiên tạo một thư mục `hop_YYYYMMDD_HHMM/`:

- `transcript.txt` — lời thoại kèm mốc thời gian (ghi liên tục trong lúc họp, nên không mất khi có sự cố).
- `canh_bao.log` — **mọi** cảnh báo, kể cả loại không gửi đi, kèm lý do (dưới mức tối thiểu / trùng / giữ lại).
- `nhan_xet.log` — chỉ có khi bật `--notes`: nhận xét của Claude sau từng lượt soi.
- `bien_ban.md` — tóm tắt; số liệu và cam kết đối tác nêu; điểm sai hoặc thiếu căn cứ **chưa được phản hồi** kèm gợi
  ý; việc cần làm tiếp; nháp email follow-up. Chỗ nghi do chép lời sai được đánh dấu `(?)`.
- `am_thanh_chua_chep/` — chỉ xuất hiện khi còn đoạn âm thanh chưa chép được lúc kết thúc (xem mục 8).

---

## 5b. Chế độ điện thoại: chỉ mang điện thoại vào phòng họp

Laptop ở nhà/văn phòng (bật, có mạng); điện thoại Android mở một trang web, thu âm và gửi về laptop qua Tailscale.
Laptop chép lời, gọi Claude, gửi Telegram như bình thường; cảnh báo và nhận xét cũng hiện ngay trên trang.

```
Điện thoại (Chrome) ──Tailscale, HTTPS──▶ Laptop: chép lời → Claude → Telegram → biên bản
```

### Cài đặt một lần

1. **Tailscale trên laptop:** cài từ https://tailscale.com/download, đăng nhập.
2. **Tailscale trên điện thoại Android:** cài app Tailscale từ Play Store, đăng nhập **cùng tài khoản**.
   Android chỉ chạy một VPN tại một thời điểm — khi họp phải tắt VPN khác (nếu có) để bật Tailscale.
3. **Bật HTTPS cho mạng Tailscale:** vào trang quản trị Tailscale → **DNS** → bật **MagicDNS** và **HTTPS
   Certificates**. (Trình duyệt chỉ cho dùng mic qua HTTPS.)
4. **Mở cổng HTTPS 8443 trỏ vào Meeting Copilot** (chạy trên laptop, một lần duy nhất, cấu hình được giữ lại):

```bash
tailscale serve --bg --https=8443 http://127.0.0.1:8770
```

   - Dùng cổng **8443** riêng để không đụng cấu hình `tailscale serve` của dự án khác (vd vnstock) đang dùng cổng 443.
     Nếu `tailscale serve status` cho thấy 8443 **đã bị dự án khác dùng**, chọn cổng khác (vd 10443): chạy lệnh trên
     với `--https=10443` và đặt `PHONE_HTTPS_PORT=10443` trong `.env` (hoặc thêm `--https-port 10443` khi chạy).
   - Xem cấu hình hiện có: `tailscale serve status`. Gỡ riêng cổng này: `tailscale serve --https=8443 off`.
   - **Đừng chạy `tailscale serve reset`** — lệnh đó xóa cả cấu hình của các dự án khác.
   - Chạy xong, `tailscale serve status` phải cho thấy dòng `:8443` **không** có chữ "Funnel". Meeting Copilot tự
     kiểm tra và **từ chối chạy** nếu cổng nội bộ của nó đang nằm sau một Funnel công khai.
   - Nếu lệnh báo lỗi cú pháp (bản Tailscale cũ/mới khác nhau), chạy `tailscale serve --help` và gửi lỗi để chỉnh.
5. **Cho laptop không ngủ khi gập nắp** (nếu để gập): Windows → Control Panel → Power Options → *Choose what closing
   the lid does* → **Do nothing** (khi cắm sạc). Trong lúc họp chương trình tự giữ máy không ngủ.

### Mỗi cuộc họp

1. Trên laptop (trước khi đi):

```bash
python -m meeting_copilot run --phone --profile deal_abc.md --notes
```

   Chương trình in ra địa chỉ dạng `https://<tên-laptop>.<tên-mạng>.ts.net:8443/?t=...`. Mã `t=` cố định (lưu ở file
   `.phone_token`, không lên Git) nên **lưu dấu trang trên điện thoại một lần** là lần sau mở lại được.
   Nếu dùng Gemini gói free, laptop sẽ hỏi `y` — gõ trước khi rời đi.
2. Trên điện thoại: bật Tailscale → mở dấu trang bằng **Chrome** → thấy "Đã kết nối laptop" → khi họp bắt đầu bấm
   **Bắt đầu ghi**, cho phép dùng micro.
3. Giữ trang mở, màn hình sáng (giảm độ sáng, úp máy xuống bàn). Trang tự giữ màn hình không tắt khi để yên.
4. Họp xong bấm **Kết thúc họp** → laptop chép nốt, viết biên bản, báo qua Telegram và hiện trên trang.

### Khi có sự cố

| Chuyện xảy ra | Chương trình làm gì |
|---|---|
| **Mất 4G / Wi-Fi** | Mic vẫn thu, trang giữ tối đa **30 phút** âm thanh và **gửi bù** khi có mạng lại — transcript liền mạch. Đừng tải lại trang lúc đang mất mạng (phần đang giữ sẽ mất) |
| **Lỡ tắt màn hình / chuyển app** | Mic **dừng** (đã thử trên Android: tắt màn hình khoảng 30 giây mất 23 giây âm thanh), đoạn đó **không thu được**. Sau ~15 giây laptop gửi Telegram "⚠️ Không nhận được âm thanh…" (đồng hồ rung). Mở lại màn hình: trang **tự bật lại mic** (đã thử trên Chrome Android, không phải bấm gì); nếu không thì bấm **Tiếp tục ghi**. Transcript ghi chú `[GHI CHÚ] Mất âm thanh 12:05–12:48` để biết đoạn nào hổng |
| **Lỡ tải lại trang** | Cuộc họp trên laptop vẫn tiếp tục; bấm Bắt đầu ghi lại. Cảnh báo cũ vẫn hiện lại trên trang |
| **Mở trang trên máy khác** | Kết nối mới thay kết nối cũ (trang cũ báo "Đã có thiết bị khác kết nối") |

Android không có cách khóa nút nguồn như Guided Access của iPhone — để điện thoại ở chỗ không dễ chạm nhầm.
Họp 1 giờ với màn hình sáng tốn khoảng 15–25% pin.

### Bảo mật của chế độ điện thoại

- Laptop chỉ nghe ở `127.0.0.1`, **không mở cổng nào ra internet**. Chỉ thiết bị trong mạng Tailscale của anh vào được
  qua `tailscale serve`, và còn phải có mã `t=`.
- **Không chia sẻ địa chỉ có mã `t=`.** Lộ mã thì xóa file `.phone_token` (chương trình tạo mã mới ở lần chạy sau),
  hoặc tự đặt mã trong `.env`: `PHONE_TOKEN=...` (ít nhất 16 ký tự).
- Âm thanh đi điện thoại → laptop qua kết nối mã hóa của Tailscale; trang **không lưu** âm thanh xuống điện thoại
  (chỉ giữ tạm trong bộ nhớ khi mất mạng, gửi xong là xóa).

---

## 6. Chỉnh độ nhạy (trong `.env`)

| Biến | Mặc định | Tác dụng |
|---|---|---|
| `MIN_SEVERITY` | 2 | 3 = chỉ rung khi phải phản hồi ngay; 1 = rung cả gợi ý nhỏ |
| `ALERT_COOLDOWN_SEC` | 60 | Khoảng nghỉ tối thiểu giữa 2 lần rung. Mức 3 luôn gửi ngay; mức thấp hơn được giữ lại và gửi khi hết khoảng nghỉ |
| `ANALYZE_EVERY_SEC` | 60 | Bao lâu Claude soi một lần. Giảm thì cảnh báo sớm hơn nhưng tốn hạn mức gói Claude hơn |
| `MIN_NEW_CHARS` | 150 | Chưa đủ chừng này ký tự mới thì chưa soi (tránh gọi Claude khi im lặng) |
| `CLAUDE_MODEL` | sonnet | `haiku` nhanh và nhẹ hạn mức hơn; `opus` kỹ hơn nhưng chậm và tốn hơn |
| `CHUNK_SEC` | 30 | Độ dài mỗi đoạn gửi đi chép lời, 10–300 giây. Tăng lên để gói free Gemini dùng được lâu hơn (300 giây ≈ 2 giờ/ngày), nhưng cảnh báo đến chậm hơn tương ứng. **Groq luôn dùng tối đa 30 giây**: thử trên ghi âm thật, gửi đoạn 5 phút cho Groq thì mất gần hết chữ có dấu |
| `GROQ_MODEL` | whisper-large-v3 | `whisper-large-v3-turbo` nhanh hơn, kém chính xác hơn một chút |

**Muốn biết Claude đang "nghĩ" gì** dù không có cảnh báo: chạy với `--notes`. Mỗi lượt soi sẽ in một dòng như
`💭 Claude: Đối tác trình bày mô hình BNPL, chưa nêu số liệu nào mâu thuẫn hồ sơ.` Nhận xét chỉ hiện trên màn hình
laptop và ghi vào `nhan_xet.log`, không gửi Telegram, không tốn thêm lượt gọi Claude.

Các cảnh báo trong cùng một lượt soi được gộp thành một lần rung. Cảnh báo trùng hoặc gần giống cảnh báo trước đó
bị chặn. Mỗi cảnh báo tối đa 20 chữ để đọc lướt được trên đồng hồ.

**Độ trễ thực tế:** từ lúc đối tác nói đến khi đồng hồ rung thường **1–2 phút** với Groq/Gemini (30 giây gom đoạn +
vài giây chép + tối đa 60 giây chờ lượt soi + khoảng 6 giây Claude), tức 1–2 nhịp hội thoại. Soniox bỏ được 30 giây đầu.

---

## 7. Độ trễ của Claude và cách tối ưu

Mỗi lượt soi, chương trình in thời gian, ví dụ: `Claude soi 412 ký tự trong 6.4s (model 2.2s + khởi động 4.2s)`.
Đo thử với `sonnet`: 5–7,5 giây mỗi lượt soi, trong đó khoảng 4 giây là Claude Code khởi động; biên bản sau họp
mất khoảng 40 giây. Với nhịp 60 giây thì không đáng kể. Nếu máy anh khởi động chậm hơn nhiều (chương trình sẽ nhắc khi vượt 8 giây):

- Kiểm tra `claude --version` là bản mới; đóng bớt ứng dụng nặng.
- Chương trình đã tắt sẵn công cụ, MCP, lệnh gạch chéo và cấu hình dự án (`--tools "" --strict-mcp-config
  --setting-sources "" --disable-slash-commands`) — đây là phần giảm thời gian khởi động nhiều nhất.
- Đổi `CLAUDE_MODEL=haiku` để phần "model" nhanh hơn.
- Hồ sơ deal nằm trong system prompt nên được Claude cache giữa các lượt gọi, đỡ tốn hạn mức.
- Nếu vẫn chậm: báo lại để chuyển sang giữ một tiến trình Claude chạy suốt cuộc họp (không phải khởi động lại mỗi lượt).

Mỗi lượt soi trừ vào hạn mức gói Claude cá nhân: họp 60 phút là khoảng 60 lượt ngắn cộng một lượt biên bản.

---

## 8. Khi mất mạng

- Chương trình **không sập**. Đoạn âm thanh chưa chép được sẽ được **giữ lại và tự thử lại** (backoff tăng dần) cho tới
  khi có mạng, rồi chép bù theo đúng thứ tự. Gặp lỗi 429 (chạm hạn mức) cũng tự chờ rồi thử lại.
- Transcript được ghi ra file liên tục, nên phần đã chép không bao giờ mất.
- Nếu tới lúc kết thúc vẫn chưa có mạng: các đoạn còn dở được lưu dạng WAV trong `hop_.../am_thanh_chua_chep/` để chép
  sau (chạy `compare` hoặc `run --file` trên các file đó). Nhớ xóa các file này khi xong việc.
- **Hết hạn mức giữa cuộc họp** (dịch vụ báo phải chờ hơn 5 phút, vd hết lượt trong ngày) hoặc sai khóa: chương
  trình dừng gọi dịch vụ đó, báo trên màn hình và Telegram, nhưng **vẫn thu âm tiếp** và lưu toàn bộ phần còn lại vào
  `am_thanh_chua_chep/`. Từ lúc đó không có cảnh báo mới, nên hãy kiểm tra hạn mức trước cuộc họp quan trọng.
- Telegram hoặc Claude lỗi tạm thời: bỏ qua lượt đó, lượt sau soi lại cả đoạn chưa soi.
- Mạng yếu: mang theo điện thoại phát wifi.

---

## 9. Bảo mật & pháp lý

- **Xin phép đối tác trước khi ghi âm.** Kiểm tra quy định nội bộ và **hỏi bộ phận compliance** trước khi dùng cho
  thông tin nội bộ / thông tin chưa công bố.
- Dữ liệu đi đâu: âm thanh → dịch vụ chép lời anh chọn (Groq / Gemini / Soniox); transcript + hồ sơ deal → Claude
  (qua Claude Code, theo điều khoản gói Claude của anh); cảnh báo ngắn → Telegram. **Cảnh báo có thể chứa số liệu
  deal** — cân nhắc trước khi bật Telegram cho deal nhạy cảm (`--no-telegram` chỉ in ra màn hình).
- Mặc định dùng dịch vụ không lưu / không huấn luyện: Groq + Zero Data Retention. Gemini gói free **không** đạt yêu
  cầu này — chỉ để thử nghiệm.
- Không commit lên Git: `.env`, `hop_*/`, `compare*.md`, mọi file âm thanh, `deal_*.md` (trừ file mẫu). `.gitignore`
  đã chặn sẵn; đừng dùng `git add -f` với các file này. **Repo hiện đang public** — càng phải giữ nguyên tắc này.
- File tạm chứa hồ sơ deal (system prompt cho Claude) được tạo trong thư mục tạm của hệ điều hành và xóa khi chương
  trình kết thúc. Claude chạy không có công cụ nào, trong thư mục trống, và không lưu phiên hội thoại.
- Ngoại lệ duy nhất: lệnh `prepare` và cờ `--verify` cho Claude dùng **công cụ tra web** (chỉ tìm kiếm và đọc trang,
  không đọc/ghi file, không chạy lệnh). Với `--verify`, Claude có hồ sơ deal và transcript trong tay khi tìm kiếm;
  Claude được dặn chỉ tìm theo tên tổ chức và chủ đề công khai, không đưa số liệu, điều khoản hay tên người vào câu
  tìm kiếm — nhưng đây là chỉ dẫn, không phải rào chắn kỹ thuật. Với deal rất nhạy cảm, đừng bật `--verify`.
- Không đưa file `.env` cho người khác. Lộ khóa thì thu hồi và tạo khóa mới.
- Cảnh báo chỉ là **gợi ý**: máy có thể nghe nhầm số. Kiểm tra lại trước khi dùng để phản bác.

---

## 10. Mẹo dùng thực tế

- Âm thanh rõ là yếu tố quan trọng nhất: đặt laptop giữa bàn hoặc cắm mic hội nghị USB đa hướng.
- Chạy thử 1–2 cuộc họp nội bộ trước để chỉnh `MIN_SEVERITY`, tránh rung liên tục.
- Nếu chương trình báo "hai đoạn liên tiếp gần như im lặng": kiểm tra mic có đang tắt tiếng hoặc chọn nhầm thiết bị
  (`--list-devices`, `--device`).

---

## 11. Kiểm thử

```bash
pip install -r requirements-dev.txt
```

```bash
python -m pytest
```

Toàn bộ test dùng mock, không gọi dịch vụ thật và không cần khóa. Thứ tự chạy thử thật trên máy anh:

1. `claude -p "xin chào"` trả lời được.
2. `compare` với Groq và Gemini trên một file ngắn.
3. `run --file ... --no-telegram` toàn luồng.
4. `run --file ...` có Telegram.
5. `run` thu từ mic trong một cuộc họp nội bộ.

---

## 12. Sự cố thường gặp

| Hiện tượng | Cách xử lý |
|---|---|
| `Không tìm thấy lệnh claude` | Cài Claude Code, mở lại terminal; hoặc đặt `CLAUDE_BIN` trong `.env` trỏ tới file chạy |
| `claude -p báo lỗi ... login` | Chạy `claude` và đăng nhập lại bằng gói Claude |
| `Chưa chọn model Gemini` | Đặt `GEMINI_STT_MODEL` trong `.env` hoặc dùng `--stt gemini-3.5-transcribe` |
| `Groq từ chối yêu cầu — HTTP 401` | Sai `GROQ_API_KEY` |
| Liên tục báo 429 | Chạm hạn mức gói free; chương trình tự chờ. Xem hạn mức ở trang Limits của Groq / Rate limit của AI Studio |
| `hết hạn mức của gemini:... phải chờ khoảng ... giờ` | Hết lượt gọi trong ngày của model đó. Đổi `--stt` sang khâu khác, hoặc bật Cloud Billing |
| `HTTP 503 — model đang quá tải phía Google` | Lỗi phía Google, chương trình tự thử lại. Kéo dài thì đổi `--stt` |
| `Không mở được mic` | `--list-devices` rồi chọn `--device`; trên Mac cấp quyền Microphone cho Terminal trong System Settings → Privacy |
| Không thấy tin Telegram | Đã nhắn cho bot ít nhất một tin chưa? `TELEGRAM_CHAT_ID` đúng chưa? |
| Chữ tiếng Việt lỗi font trên Windows | Dùng Windows Terminal hoặc PowerShell bản mới |

---

## 13. Ghi chú kỹ thuật

- Mã nguồn trong `meeting_copilot/`. Mọi khâu chép lời cài chung interface `Transcriber` (`stt/base.py`): thêm dịch vụ
  mới chỉ cần thêm một file trong `stt/` và một nhánh trong `stt/__init__.py`.
- `reference/` là bản mẫu ban đầu (Soniox + Anthropic API), giữ lại để tham khảo; không còn được dùng.
- Soniox: model `stt-rt-v6` (đổi bằng `SONIOX_MODEL`), khóa gửi qua header Authorization, kết thúc luồng bằng khung
  text rỗng. Khi rớt kết nối, chương trình tự nối lại; vài giây âm thanh đang gửi dở lúc rớt có thể mất.
- Model Gemini và hạn mức thay đổi theo thời gian — khi Google đổi model, chỉ cần sửa `GEMINI_STT_MODEL`.
