"""Zero-dependency Telegram alert helper (optional).

Set environment variables to enable live Telegram alerts:
  TELEGRAM_BOT_TOKEN=123456:ABC...
  TELEGRAM_CHAT_ID=987654321
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from typing import Dict


class TelegramNotifier:
    def __init__(self, cooldown_sec: int = 300) -> None:
        self.token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
        self.chat_id = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
        self.cooldown_sec = cooldown_sec
        self._last_sent: Dict[str, float] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def send_once(self, dedupe_key: str, text: str) -> bool:
        if not self.enabled:
            return False
        now = time.time()
        if now - self._last_sent.get(dedupe_key, 0.0) < self.cooldown_sec:
            return False
        self._last_sent[dedupe_key] = now
        try:
            url = f"https://api.telegram.org/bot{self.token}/sendMessage"
            body = json.dumps(
                {
                    "chat_id": self.chat_id,
                    "text": text,
                    "disable_web_page_preview": True,
                }
            ).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=8):
                return True
        except Exception:
            return False
