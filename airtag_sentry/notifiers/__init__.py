"""Pluggable notification backends: Telegram, Web Push.

Each backend implements the same tiny Notifier protocol; build_notifiers() includes
whichever backends have their config/credentials present and broadcasts every alert
to all of them.
"""

from __future__ import annotations

import logging
from typing import Protocol

from airtag_sentry.config import Config

logger = logging.getLogger(__name__)


class Notifier(Protocol):
    def send(self, title: str, message: str) -> None: ...


def build_notifiers(cfg: Config, conn) -> list[Notifier]:
    from airtag_sentry import keystore
    from airtag_sentry.db import get_telegram_credentials
    from airtag_sentry.notifiers.telegram import TelegramNotifier
    from airtag_sentry.notifiers.webpush import WebPushNotifier

    notifiers: list[Notifier] = []
    telegram = get_telegram_credentials(conn)
    if telegram:
        bot_token = keystore.decrypt(cfg.key_encryption_key, telegram.bot_token_encrypted)
        notifiers.append(TelegramNotifier(bot_token, telegram.chat_id))
    if cfg.notifications.webpush:
        notifiers.append(WebPushNotifier(cfg.database_url, cfg.notifications.webpush))
    return notifiers


def filter_notifiers(
    notifiers: list[Notifier], *, notify_telegram: bool = True, notify_webpush: bool = True
) -> list[Notifier]:
    """Filters configured notifiers according to an object's channel routing."""
    allowed = {"telegram": notify_telegram, "webpush": notify_webpush}
    return [n for n in notifiers if allowed.get(getattr(n, "channel", ""), True)]


def notify_all(
    notifiers: list[Notifier], title: str, message: str, *, data: dict[str, object] | None = None
) -> None:
    if not notifiers:
        logger.warning("No notification channel configured - dropping '%s'.", title)
    for notifier in notifiers:
        try:
            if data is not None and getattr(notifier, "supports_data", False):
                notifier.send(title, message, data=data)  # type: ignore[call-arg]
            else:
                notifier.send(title, message)
            logger.info("Notifier %r sent '%s'.", notifier, title)
        except Exception:
            logger.exception("Notifier %r failed to send", notifier)
