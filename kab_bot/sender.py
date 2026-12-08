from __future__ import annotations

from .clock import clock, utc_now

import asyncio
import json
import time
from datetime import datetime, timezone
import urllib.error
import urllib.request
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .texts import BOT_DESCRIPTION, BOT_SHORT_DESCRIPTION


class TelegramError(RuntimeError):
    def __init__(self, code, retry_after=0):
        super().__init__("Telegram API error %s" % code)
        self.code = code
        self.retry_after = max(0, int(retry_after))
        self.permanent = code in (400, 403, 404)


class LocalRateLimit(TelegramError):
    """Scheduling delay before an HTTP request, not a Telegram failure."""
    def __init__(self, delay):
        super().__init__(429, max(1, int(delay + 0.999)))
        self.delay = delay


class DeliveryExpired(RuntimeError):
    pass


class BotApiSender:
    def __init__(self, token: str, chat_ids: Iterable[int]):
        self.token = token
        self.chat_ids: Tuple[int, ...] = tuple(dict.fromkeys(chat_ids))
        self._rate_lock = asyncio.Lock()
        self._next_global = 0.0
        self._next_chat = {}
        if not self.chat_ids:
            raise ValueError("TG_ALLOWED_CHAT_IDS не може бути порожнім")

    def _request_sync(self, method: str, values: Dict[str, Any], timeout: int = 20) -> Dict[str, Any]:
        url = "https://api.telegram.org/bot%s/%s" % (self.token, method)
        body = json.dumps(values, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if not payload.get("ok"):
                raise TelegramError(payload.get("error_code", 500), payload.get("parameters", {}).get("retry_after", 0))
            return payload
        except urllib.error.HTTPError as error:
            try:
                payload = json.loads(error.read().decode("utf-8"))
                retry_after = payload.get("parameters", {}).get("retry_after", 0)
            except (ValueError, AttributeError):
                retry_after = 0
            raise TelegramError(error.code, retry_after) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise TelegramError(503) from None

    def _send_sync(self, chat_id: int, text: str, parse_mode: Optional[str] = None) -> None:
        values: Dict[str, Any] = {"chat_id": chat_id, "text": text}
        if parse_mode:
            values["parse_mode"] = parse_mode
        self._request_sync("sendMessage", values)

    def _configure_profile_sync(self) -> None:
        self._request_sync("setMyShortDescription", {"short_description": BOT_SHORT_DESCRIPTION})
        self._request_sync("setMyDescription", {"description": BOT_DESCRIPTION})

    def _get_updates_sync(self, offset: Optional[int], timeout: int) -> List[Dict[str, Any]]:
        values: Dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message"]}
        if offset is not None:
            values["offset"] = offset
        payload = self._request_sync("getUpdates", values, timeout=timeout + 10)
        return list(payload.get("result", []))

    async def configure_profile(self) -> None:
        await asyncio.to_thread(self._configure_profile_sync)

    async def send_to(self, chat_id: int, text: str, parse_mode: Optional[str] = None) -> None:
        async with self._rate_lock:
            current = time.monotonic()
            delay = max(self._next_global, self._next_chat.get(chat_id, 0)) - current
            if delay > 0:
                # Let the durable queue wait; sleeping here could outlive a
                # notification's expiry before the HTTP request even starts.
                raise LocalRateLimit(delay)
            self._next_global = time.monotonic() + 0.05
            self._next_chat[chat_id] = time.monotonic() + (3.1 if chat_id < 0 else 1.05)
        try:
            await asyncio.to_thread(self._send_sync, chat_id, text, parse_mode)
        except TelegramError as error:
            if error.code == 429:
                self._next_global = max(self._next_global, time.monotonic() + error.retry_after)
            raise

    async def send_notification(self, chat_id, text, expires_at):
        while True:
            remaining = (expires_at - utc_now()).total_seconds()
            if remaining <= 0:
                raise DeliveryExpired()
            try:
                await self.send_to(chat_id, text)
                return
            except LocalRateLimit as error:
                # Wait only for the actual pacing interval. Do not turn a
                # local 50 ms / 1 s delay into exponential delivery backoff.
                await asyncio.sleep(min(error.delay, remaining))

    async def send(self, text: str) -> None:
        errors = []
        for chat_id in self.chat_ids:
            try:
                await self.send_to(chat_id, text)
            except Exception as error:
                errors.append(error)
        if errors:
            raise errors[0]

    async def get_updates(self, offset: Optional[int], timeout: int = 25) -> List[Dict[str, Any]]:
        return await asyncio.to_thread(self._get_updates_sync, offset, timeout)
