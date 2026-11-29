"""Удаление публичных карточек забаненных пользователей из чатов."""

import asyncio
from itertools import groupby
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import Message

import dating_db

logger = logging.getLogger(__name__)


async def delete_card_messages(bot: Bot, chat_id: int, message_ids: list[int]) -> None:
    try:
        await bot.delete_messages(chat_id, message_ids)
    except TelegramForbiddenError:
        pass
    except TelegramBadRequest as exc:
        if "chat not found" not in str(exc).lower():
            # Telegram отклоняет пакет, если одно из сообщений уже нельзя удалить.
            for message_id in message_ids:
                try:
                    await bot.delete_message(chat_id, message_id)
                except (TelegramBadRequest, TelegramForbiddenError):
                    pass
    await dating_db.forget_card_messages(chat_id, message_ids)


async def track_card(bot: Bot, profile_id: int, chat_id: int, *messages: Message) -> bool:
    visible = await dating_db.record_card_messages(
        profile_id, chat_id,
        [(message.message_id, int(message.date.timestamp())) for message in messages],
    )
    if not visible:
        try:
            await delete_card_messages(bot, chat_id, [message.message_id for message in messages])
        except TelegramAPIError:
            logger.warning("Удаление карточки %s отложено до следующего цикла", profile_id)
    return visible


async def monitor_blocked_cards(bot: Bot) -> None:
    """Периодически убирает карточки после любого способа бана."""
    while True:
        delay = 10
        try:
            rows = await dating_db.blocked_card_messages()
            for chat_id, group in groupby(rows, key=lambda row: row[0]):
                ids = [message_id for _, message_id in group]
                for start in range(0, len(ids), 100):
                    try:
                        await delete_card_messages(bot, chat_id, ids[start:start + 100])
                    except TelegramRetryAfter:
                        raise
                    except TelegramAPIError as exc:
                        logger.warning("Очистка карточек в чате %s: %s", chat_id, type(exc).__name__)
        except TelegramRetryAfter as exc:
            delay = max(delay, exc.retry_after)
        except Exception:
            logger.exception("Не удалось обработать карточки забаненных пользователей")
        await asyncio.sleep(delay)
