"""Telegram Bot API calls with credential-safe errors."""

import requests

from config import TELEGRAM_BOT_TOKEN


class TelegramUnavailable(RuntimeError):
    """Telegram could not deliver the requested message."""


class TelegramBlocked(TelegramUnavailable):
    """The recipient blocked the bot; the saved link should be removed."""


def send_message(chat_id, text):
    if not TELEGRAM_BOT_TOKEN:
        raise TelegramUnavailable("Telegram bot is not configured")
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": str(chat_id), "text": str(text)[:4096]},
            timeout=(5, 15),
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        # Never include the exception string: it can contain the tokenized URL.
        raise TelegramUnavailable("Telegram Bot API request failed") from None
    if response.status_code == 403:
        raise TelegramBlocked("Telegram recipient blocked the bot")
    if not response.ok:
        raise TelegramUnavailable(f"Telegram Bot API returned HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise TelegramUnavailable("Telegram returned an invalid response") from None
    if not isinstance(payload, dict) or not payload.get("ok"):
        raise TelegramUnavailable("Telegram did not accept the message")
    return payload.get("result")
