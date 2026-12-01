"""Gửi cảnh báo qua Telegram (điện thoại / đồng hồ rung). Mất mạng không được làm sập copilot."""
from __future__ import annotations

import httpx


class Notifier:
    def __init__(self, token: str = "", chat_id: str = "", enabled: bool = True,
                 client: httpx.Client | None = None, log=print):
        self.enabled = bool(enabled and token and chat_id)
        self._token = token
        self._chat_id = chat_id
        self._client = client or (httpx.Client(timeout=15) if self.enabled else None)
        self._log = log
        self.mirror = None   # hàm nhận bản sao mỗi tin (vd hiện lên trang điện thoại)

    def send(self, text: str) -> bool:
        """In ra màn hình; nếu bật Telegram thì gửi kèm. Trả về True khi Telegram nhận."""
        self._log(f"\n>>> {text}\n")
        if self.mirror:
            try:
                self.mirror(text)
            except Exception:
                pass
        if not self.enabled:
            return False
        try:
            resp = self._client.post(
                f"https://api.telegram.org/bot{self._token}/sendMessage",
                json={"chat_id": self._chat_id, "text": text, "disable_web_page_preview": True},
            )
        except httpx.HTTPError as e:
            # KHÔNG in nội dung lỗi: URL trong đó chứa token của bot.
            self._log(f"(Không gửi được Telegram: {type(e).__name__})")
            return False
        if resp.status_code != 200:
            try:
                desc = resp.json().get("description", "")
            except Exception:
                desc = ""
            self._log(f"(Telegram từ chối: HTTP {resp.status_code} {desc})")
            return False
        return True
