"""Register the Telegram webhook intentionally; not invoked on application startup."""
import os
from urllib.parse import urlsplit

from . import tasks, serverless


def main():
    url = os.environ.get("ROOMRENT_APP_URL", "").rstrip("/")
    secret = os.environ.get("ROOMRENT_WEBHOOK_SECRET", "")
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or parts.path):
        raise SystemExit("ROOMRENT_APP_URL must be the HTTPS service origin.")
    if not tasks.bot_token() or not serverless.authorized("ROOMRENT_WEBHOOK_SECRET", secret):
        raise SystemExit("Configure the Telegram token and strong webhook secret.")
    try:
        tasks.telegram_call("setWebhook", {
            "url": url + "/api/telegram/webhook",
            "secret_token": secret, "max_connections": 1,
            "allowed_updates": ["message", "my_chat_member", "callback_query"],
            "drop_pending_updates": False,
        })
    except tasks.TelegramError:
        raise SystemExit("Telegram webhook registration failed; check configuration.") from None
    print("Telegram webhook registered.")


if __name__ == "__main__":
    main()
