import asyncio
import logging
import aiosqlite
import time
import re
import random

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

import db
import subgram
import flyer_ads
import botohub
from config import config

logger = logging.getLogger(__name__)
router = Router(name="browse")


async def safe_answer(
    callback: CallbackQuery, text: str = "", show_alert: bool = False
) -> None:
    """callback.answer(), который не падает на устаревшем callback query.

    У Telegram есть ~15 секунд на ответ. Если хендлер отработал дольше
    (медленный ответ рекламной сети, флуд-лимиты при отправке уведомлений),
    прилетает "query is too old" - для пользователя это уже неважно,
    поэтому просто пишем в debug-лог вместо трейсбека.
    """
    try:
        await callback.answer(text, show_alert=show_alert)
    except Exception as e:
        logger.debug("Не удалось ответить на callback: %s", e)


def mask_name(name: str) -> str:
    if not name:
        return "Аноним"
    if len(name) <= 1:
        return name + "*"
    if len(name) <= 2:
        return name[0] + "*" * (len(name) - 1)
    if len(name) == 3:
        return name[0] + "*" + name[-1]
    return name[0] + "*" * (len(name) - 2) + name[-1]


def get_user_display_name(user_data: dict) -> str:
    name = user_data.get('name') or user_data.get('username') or "Аноним"
    return mask_name(name)


async def _find_owner(kruzhok_id: int) -> int | None:
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT owner_id FROM kruzhki WHERE kruzhok_id = ?", (kruzhok_id,)
        )
        row = await cur.fetchone()
        return row[0] if row else None


def _get_emoji_html(emoji_id: str, fallback: str = "•") -> str:
    """Возвращает HTML-тег для премиум эмодзи по его ID."""
    if emoji_id and emoji_id.isdigit():
        return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'
    return fallback


def get_premium_emoji(emoji_id: str, fallback: str = "•") -> str:
    """Возвращает HTML-тег для премиум эмодзи по ID."""
    if emoji_id and emoji_id.isdigit():
        return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'
    return fallback


def is_valid_photo_id(photo_id: str) -> bool:
    """Проверяет, является ли photo_id валидным."""
    if not photo_id:
        return False
    return photo_id.startswith("AgAC") or photo_id.startswith("BQAC")


def strip_html(text: str) -> str:
    """
    Удаляет HTML-теги из текста, НО сохраняет:
    - переносы строк
    - видимый текст внутри tg-emoji
    """
    text = re.sub(r'<tg-emoji[^>]*>(.*?)</tg-emoji>', r'\1', text)
    text = re.sub(r'</?(?:b|i|u|s|a|code|pre|spoiler|tg-spoiler)[^>]*>', '', text)
    return text.strip()


async def _clear_broken_photo(user_id: int) -> None:
    """Очищает битый photo_id пользователя."""
    try:
        async with aiosqlite.connect(config.db_path) as conn:
            await conn.execute(
                "UPDATE users SET photo_id = NULL WHERE user_id = ?",
                (user_id,)
            )
            await conn.commit()
            logger.info(f"Очищен битый photo_id для пользователя {user_id}")
    except Exception as e:
        logger.error(f"Не удалось очистить photo_id для {user_id}: {e}")


async def _kruzhok_kb(kruzhok_id: int) -> InlineKeyboardMarkup:
    likes, dislikes = await db.get_reaction_counts(kruzhok_id)

    like_button = InlineKeyboardButton(
        text=f" {likes}",
        callback_data=f"like:{kruzhok_id}"
    )
    if config.icon_like:
        like_button.icon_custom_emoji_id = config.icon_like

    dislike_button = InlineKeyboardButton(
        text=f" {dislikes}",
        callback_data=f"dislike:{kruzhok_id}"
    )
    if config.icon_dislike:
        dislike_button.icon_custom_emoji_id = config.icon_dislike

    reveal_button = InlineKeyboardButton(
        text="Узнать автора",
        callback_data=f"reveal:{kruzhok_id}"
    )
    if config.icon_reveal:
        reveal_button.icon_custom_emoji_id = config.icon_reveal

    more_button = InlineKeyboardButton(
        text="Кружки пользователя",
        callback_data=f"more:{kruzhok_id}"
    )
    if config.icon_more:
        more_button.icon_custom_emoji_id = config.icon_more

    next_button = InlineKeyboardButton(
        text="Следующий",
        callback_data="next_kruzhok"
    )
    if config.icon_next:
        next_button.icon_custom_emoji_id = config.icon_next
    next_button.style = "success"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [like_button, dislike_button],
            [reveal_button],
            [more_button],
            [next_button],
        ]
    )


def _no_money_kb() -> InlineKeyboardMarkup:
    buy_btn = InlineKeyboardButton(
        text="Купить монеты",
        callback_data="go_shop"
    )
    buy_emoji = getattr(config, 'icon_emoji_buy_views', '')
    if buy_emoji:
        buy_btn.icon_custom_emoji_id = buy_emoji

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [buy_btn],
        ]
    )


def _channels_kb() -> InlineKeyboardMarkup:
    buttons = []
    row = []

    for i, channel in enumerate(config.channels, 1):
        row.append(
            InlineKeyboardButton(
                text=channel['name'],
                url=channel['url']
            )
        )
        if i % 2 == 0:
            buttons.append(row)
            row = []

    if row:
        buttons.append(row)

    buttons.append([
        InlineKeyboardButton(
            text="Проверить подписку",
            callback_data="check_subscription"
        )
    ])

    buttons.append([
        InlineKeyboardButton(
            text="Отключить рекламу (50)",
            callback_data="disable_ads"
        )
    ])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def _subgram_kb(sponsors: list[dict]) -> InlineKeyboardMarkup:
    buttons = []
    row = []
    sponsor_emoji_id = getattr(config, 'icon_emoji_sponsor', '')

    for i, sponsor in enumerate(sponsors, 1):
        link = subgram.sponsor_link(sponsor)
        if not link:
            continue
        btn = InlineKeyboardButton(
            text="Подписаться",
            url=link,
        )
        if sponsor_emoji_id:
            btn.icon_custom_emoji_id = sponsor_emoji_id
        row.append(btn)
        if i % 2 == 0:
            buttons.append(row)
            row = []

    if row:
        buttons.append(row)

    check_btn = InlineKeyboardButton(
        text="✅ Проверить подписку",
        callback_data="subgram_check"
    )
    check_btn.style = "success"
    buttons.append([check_btn])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def _check_subgram(user_id: int, bot: Bot, chat_id: int, user=None) -> bool:
    """
    Спрашивает у SubGram, нужно ли показать рекламу этому юзеру.
    Возвращает True, если реклама показана и юзер заблокирован до подписки.
    Если SubGram не настроен/недоступен - ничего не блокирует (fail-open).
    """
    if not config.subgram_api_key:
        return False

    response = await subgram.request_sponsors(
        user_id=user_id,
        chat_id=chat_id,
        first_name=getattr(user, "first_name", None) if user else None,
        username=getattr(user, "username", None) if user else None,
        language_code=getattr(user, "language_code", None) if user else None,
        is_premium=bool(getattr(user, "is_premium", False)) if user else False,
    )

    if response is None:
        # SubGram недоступен - не блокируем пользователя
        return False

    status = response.get("status")

    if status == "warning":
        sponsors = subgram.extract_sponsors(response)
        pending = [s for s in sponsors if subgram.sponsor_is_pending(s)]

        if not pending:
            # SubGram сказал "warning", но подписываться не на что - пропускаем
            return False

        links = [
            {"text": subgram.sponsor_button_text(sp), "url": subgram.sponsor_link(sp)}
            for sp in pending
            if subgram.sponsor_link(sp)
        ]
        sent = await bot.send_message(
            chat_id,
            GATE_TEXT,
            reply_markup=_frozen_gate_kb(links, "subgram_check"),
        )
        # Замораживаем показанный список: перепроверять будем ИМЕННО эти каналы
        await db.gate_mark_shown(
            user_id,
            provider="subgram",
            payload={"text": GATE_TEXT, "links": links, "check": "subgram_check"},
            message_id=sent.message_id,
        )
        return True

    if status == "error":
        # По документации SubGram при ошибке пользователя нужно пропускать
        logger.warning("SubGram вернул error: %s", response.get("message"))
        return False

    if status == "ok":
        return False

    # Неизвестный статус - не блокируем, но логируем на случай,
    # если SubGram поменяет формат ответа.
    logger.info("SubGram: неожиданный status=%r в ответе: %s", status, response)
    return False


def _botohub_kb(links: list[str]) -> InlineKeyboardMarkup:
    buttons = []
    row = []
    sponsor_emoji_id = getattr(config, 'icon_emoji_sponsor', '')

    for i, link in enumerate(links, 1):
        btn = InlineKeyboardButton(
            text="Подписаться",
            url=link,
        )
        if sponsor_emoji_id:
            btn.icon_custom_emoji_id = sponsor_emoji_id
        row.append(btn)
        if i % 2 == 0:
            buttons.append(row)
            row = []

    if row:
        buttons.append(row)

    check_btn = InlineKeyboardButton(
        text="✅ Проверить подписку",
        callback_data="botohub_check"
    )
    check_btn.style = "success"
    buttons.append([check_btn])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def _check_botohub(user_id: int, bot: Bot, chat_id: int) -> bool:
    """
    Спрашивает у BotoHub, нужно ли показать рекламу этому юзеру.
    Возвращает True, если реклама показана и юзер заблокирован до подписки.
    Если BotoHub не настроен/недоступен - ничего не блокирует (fail-open).
    """
    if not config.botohub_api_key:
        return False

    response = await botohub.request_tasks(chat_id=user_id)

    if response is None:
        # BotoHub недоступен - не блокируем пользователя
        return False

    if response.get("skip") or response.get("completed"):
        return False

    links = botohub.extract_links(response)
    if not links:
        return False

    frozen_links = [{"text": "Подписаться", "url": link} for link in links]
    sent = await bot.send_message(
        chat_id,
        GATE_TEXT,
        reply_markup=_frozen_gate_kb(frozen_links, "botohub_check"),
    )
    await db.gate_mark_shown(
        user_id,
        provider="botohub",
        payload={"text": GATE_TEXT, "links": frozen_links, "check": "botohub_check"},
        message_id=sent.message_id,
    )
    return True


GATE_TEXT = (
    "Перед просмотром кружков подпишитесь на каналы:\n\n"
    "После подписки нажмите «Проверить подписку»"
)


def _frozen_gate_kb(links: list[dict], check_callback: str) -> InlineKeyboardMarkup:
    """Строит клавиатуру блока ОП из сохранённого списка ссылок.

    Используется и при первом показе, и при переотправке того же блока, так что
    пользователь всегда видит ОДНИ И ТЕ ЖЕ каналы, а не новую подборку от
    рекламной сети при каждом нажатии "Проверить подписку".
    """
    sponsor_emoji_id = getattr(config, "icon_emoji_sponsor", "")
    buttons: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []

    for i, link in enumerate(links, 1):
        url = link.get("url")
        if not url:
            continue
        btn = InlineKeyboardButton(text=link.get("text") or "Подписаться", url=url)
        if sponsor_emoji_id:
            btn.icon_custom_emoji_id = sponsor_emoji_id
        row.append(btn)
        if i % 2 == 0:
            buttons.append(row)
            row = []

    if row:
        buttons.append(row)

    check_btn = InlineKeyboardButton(
        text="✅ Проверить подписку", callback_data=check_callback
    )
    check_btn.style = "success"
    buttons.append([check_btn])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def _resend_frozen_gate(
    bot: Bot, chat_id: int, user_id: int, only_if_missing: bool = True
) -> bool:
    """Переотправляет пользователю ТОТ ЖЕ блок ОП, что он видел изначально.

    only_if_missing=True (по умолчанию) - НЕ отправляет копию, если блок уже
    висит в чате. Именно бесконтрольная переотправка приводила к тому, что
    после каждого нажатия "Проверить подписку" в чате появлялся ещё один
    блок подписки. Нужное сообщение уже есть выше - достаточно алерта.

    Возвращает False, если сохранённого блока нет (тогда вызывающий код
    показывает блок заново через рекламную сеть).
    """
    frozen = await db.gate_get_frozen(user_id)
    payload = frozen.get("payload") or {}
    links = payload.get("links") or []

    if not links:
        return False

    # Блок уже отправлен и его id известен - второй раз не шлём
    if only_if_missing and frozen.get("message_id"):
        return True

    try:
        sent = await bot.send_message(
            chat_id,
            payload.get("text") or GATE_TEXT,
            reply_markup=_frozen_gate_kb(links, payload.get("check") or "gate_recheck"),
        )
        await db.gate_update_message_id(user_id, sent.message_id)
        return True
    except Exception as e:
        logger.warning("Не удалось переотправить блок ОП пользователю %s: %s", user_id, e)
        return False


async def _subgram_is_clear(user_id: int, chat_id: int, user=None) -> bool:
    """Проверяет статус подписки в SubGram, НИЧЕГО не отправляя пользователю."""
    if not config.subgram_api_key:
        return True

    response = await subgram.request_sponsors(
        user_id=user_id,
        chat_id=chat_id,
        first_name=getattr(user, "first_name", None) if user else None,
        username=getattr(user, "username", None) if user else None,
        language_code=getattr(user, "language_code", None) if user else None,
        is_premium=bool(getattr(user, "is_premium", False)) if user else False,
    )

    # Сеть недоступна или ошибка - пропускаем (fail-open)
    if response is None:
        return True

    status = response.get("status")
    if status in ("ok", "error"):
        return True
    if status == "warning":
        sponsors = subgram.extract_sponsors(response)
        return not [s for s in sponsors if subgram.sponsor_is_pending(s)]
    return True


async def _botohub_is_clear(user_id: int) -> bool:
    """Проверяет статус подписки в BotoHub, НИЧЕГО не отправляя пользователю."""
    if not config.botohub_api_key:
        return True

    response = await botohub.request_tasks(chat_id=user_id)
    if response is None:
        return True
    if response.get("skip") or response.get("completed"):
        return True
    return not botohub.extract_links(response)


async def recheck_frozen_gate(
    user_id: int, bot: Bot, chat_id: int, user=None
) -> bool | None:
    """Перепроверяет ТОЛЬКО тот источник ОП, который показал блок изначально.

    Возвращает:
      True  - подписка подтверждена, можно пускать дальше;
      False - всё ещё не подписан (список каналов при этом НЕ обновляем);
      None  - неизвестно, какой источник показывал блок (нужна полная проверка).
    """
    frozen = await db.gate_get_frozen(user_id)
    provider = frozen.get("provider")

    if provider == "subgram":
        return await _subgram_is_clear(user_id, chat_id, user=user)
    if provider == "botohub":
        return await _botohub_is_clear(user_id)
    if provider == "channels":
        return await _own_channels_all_subscribed(user_id, bot)
    if provider == "flyer":
        return await flyer_ads.check_flyer(
            user_id, language_code=getattr(user, "language_code", None) if user else None
        )

    return None


async def gate_passed_and_continue(
    user_id: int, bot: Bot, chat_id: int, message: Message | None = None, user=None
) -> None:
    """Общий финал успешной проверки: снимаем блок и показываем кружок."""
    await db.gate_mark_passed(user_id)
    if message is not None:
        try:
            await message.delete()
        except Exception:
            pass
    await _next_kruzhok_no_delay(user_id, bot, chat_id, user=user)

GATE_BLOCKED_TEXT = (
    "⛔ <b>Доступ закрыт</b>\n\n"
    "Чтобы продолжить пользоваться ботом, подпишитесь на каналы из сообщения выше "
    "и нажмите «Проверить подписку»."
)


def _gate_recheck_kb() -> InlineKeyboardMarkup:
    """Универсальная кнопка перепроверки подписки.

    Нужна как запасной выход: какой бы рекламной сетью ни был показан блок ОП,
    пользователь всегда может перепроверить подписку и разблокироваться.
    """
    btn = InlineKeyboardButton(
        text="✅ Проверить подписку",
        callback_data="gate_recheck",
    )
    btn.style = "success"
    return InlineKeyboardMarkup(inline_keyboard=[[btn]])


async def notify_gate_blocked(bot: Bot, chat_id: int, user_id: int) -> None:
    """Напоминает заблокированному пользователю, что нужно подписаться.

    Вызывается из SubscriptionGateMiddleware при попытке потыкать кнопки, пока
    висит непройденная ОП. Частота ограничена GATE_HINT_COOLDOWN_SECONDS.

    Напоминание отправляется ОТВЕТОМ на исходный блок с каналами - так
    пользователь может тапнуть по цитате и сразу перейти к нужным кнопкам,
    а в чат не сыплются копии самого блока.
    """
    if not await db.gate_take_hint_slot(user_id):
        return

    frozen = await db.gate_get_frozen(user_id)
    reply_to = frozen.get("message_id")

    try:
        await bot.send_message(
            chat_id,
            GATE_BLOCKED_TEXT,
            reply_markup=_gate_recheck_kb(),
            parse_mode="HTML",
            reply_to_message_id=reply_to,
        )
    except Exception:
        # Исходное сообщение могли удалить - шлём без ответа
        try:
            await bot.send_message(
                chat_id,
                GATE_BLOCKED_TEXT,
                reply_markup=_gate_recheck_kb(),
                parse_mode="HTML",
            )
        except Exception as e:
            logger.debug(
                "Не удалось отправить напоминание об ОП пользователю %s: %s", user_id, e
            )


async def _show_own_channels_gate(chat_id: int, user_id: int, bot: Bot) -> None:
    """Показывает блок подписки на собственные каналы бота (CHANNELS в .env)."""
    await db.increment_ads_shown(user_id)
    await db.reset_subscriptions_after_ads(user_id)

    text = "Перед просмотром кружков подпишитесь на каналы:\n\n"
    for i, channel in enumerate(config.channels, 1):
        text += str(i) + ". " + channel['name'] + "\n"

    text += "\nПосле подписки нажмите «Проверить подписку»"

    sent = await bot.send_message(chat_id, text, reply_markup=_channels_kb())

    links = [
        {"text": ch["name"], "url": ch["url"]} for ch in config.channels
    ]
    await db.gate_mark_shown(
        user_id,
        provider="channels",
        payload={"text": text, "links": links, "check": "check_subscription"},
        message_id=sent.message_id,
    )


async def _own_channels_all_subscribed(user_id: int, bot: Bot) -> bool:
    """Проверяет подписку на собственные каналы бота."""
    for channel in config.channels:
        try:
            member = await bot.get_chat_member(channel['id'], user_id)
            if member.status not in ['member', 'administrator', 'creator']:
                return False
        except Exception as e:
            logger.warning("Ошибка проверки подписки на %s: %s", channel['id'], e)
            return False
    return True


async def _run_subscription_providers(user_id: int, bot: Bot, chat_id: int, user=None) -> bool:
    """Прогоняет все источники ОП по очереди.

    Возвращает True, если какой-то из них показал пользователю блок подписки
    (то есть контент показывать нельзя).
    """
    # 1) Flyer - сам отправляет юзеру блок подписки своими средствами,
    # поэтому список его каналов мы не контролируем и сохранить не можем.
    language_code = getattr(user, "language_code", None) if user else None
    if not await flyer_ads.check_flyer(user_id, language_code=language_code):
        await db.gate_mark_shown(user_id, provider="flyer")
        return True

    # 2) SubGram - блок рисуем сами
    if await _check_subgram(user_id, bot, chat_id, user=user):
        return True

    # 3) BotoHub - блок тоже рисуем сами
    if await _check_botohub(user_id, bot, chat_id):
        return True

    # 4) Собственные каналы бота
    if config.force_subscription and config.channels:
        if not await _own_channels_all_subscribed(user_id, bot):
            await _show_own_channels_gate(chat_id, user_id, bot)
            return True

    return False


async def ensure_subscription(
    user_id: int,
    bot: Bot,
    chat_id: int,
    user=None,
    force_check: bool = False,
) -> bool:
    """Главная точка входа для обязательной подписки.

    Возвращает True, если пользователю показан блок ОП и контент показывать НЕЛЬЗЯ.

    Правила:
      * новый пользователь смотрит FORCE_SUB_AFTER_VIEWS кружков бесплатно;
      * тот, кто уже проходил проверку, не видит ОП FORCE_SUB_COOLDOWN_HOURS часов;
      * пока ОП не пройдена, пользователь помечен как pending и заблокирован
        (см. SubscriptionGateMiddleware) - потыкать другие кнопки не получится.
    """
    # Админов не мучаем
    if user_id in config.admin_ids:
        return False

    # Купил "отключить рекламу" - ОП не показываем и снимаем блокировку
    if await db.is_ads_disabled(user_id):
        await db.gate_clear_pending(user_id)
        return False

    # ВАЖЕН ПОРЯДОК: сначала смотрим, не висит ли уже непройденный блок ОП.
    # Если он висит - перепроверяем ровно те каналы, что показали, и НЕ
    # запрашиваем у рекламной сети новый список.
    if await db.gate_is_pending(user_id):
        result = await recheck_frozen_gate(user_id, bot, chat_id, user=user)
        if result is True:
            await db.gate_mark_passed(user_id)
            return False
        if result is False:
            # Блок уже висит в чате выше - копию не отправляем
            await _resend_frozen_gate(bot, chat_id, user_id, only_if_missing=True)
            return True

    # force_check=True - принудительная перепроверка (кнопка "Проверить подписку")
    if not force_check and not await db.gate_should_show(user_id):
        return False

    if await _run_subscription_providers(user_id, bot, chat_id, user=user):
        # Провайдеры сами сохранили показанный блок через gate_mark_shown().
        # На случай, если какой-то из них этого не сделал (Flyer рисует блок
        # сам), помечаем блокировку здесь.
        if not await db.gate_is_pending(user_id):
            await db.gate_mark_shown(user_id, provider="flyer")
        return True

    # Показывать нечего / пользователь уже на всё подписан - засчитываем проверку
    # и включаем таймаут на FORCE_SUB_COOLDOWN_HOURS часов.
    await db.gate_mark_passed(user_id)
    return False


async def _check_and_show_ads(
    user_id: int, bot: Bot, chat_id: int, force: bool = False, user=None
) -> bool:
    """Обратно совместимая обёртка над ensure_subscription()."""
    return await ensure_subscription(user_id, bot, chat_id, user=user)


async def _show_ads(chat_id: int, user_id: int, bot: Bot) -> None:
    """Совместимость со старым кодом: показать блок собственных каналов."""
    await _show_own_channels_gate(chat_id, user_id, bot)


async def update_streak(user_id: int) -> None:
    """Обновляет счётчик дней подряд ("стрик").

    ВАЖНО: используем сохранённый db.user_streaks.last_day, а НЕ последнюю
    запись из kruzhok_views - к моменту вызова этой функции просмотр текущего
    кружка уже записан в kruzhok_views (см. _send_kruzhok), поэтому "последний
    просмотр" всегда был бы равен "сегодня", и стрик никогда бы не увеличивался.
    """
    last_day = await db.get_streak_last_day(user_id)
    today = int(time.time() / 86400)

    if last_day is None:
        await db.set_streak(user_id, 1, today)
    elif last_day == today:
        pass  # сегодня уже засчитано - ничего не делаем
    elif last_day == today - 1:
        current_streak = await db.get_streak_days(user_id)
        await db.set_streak(user_id, current_streak + 1, today)
    else:
        await db.set_streak(user_id, 1, today)  # был пропуск дня(ей) - начинаем заново


async def _send_kruzhok(chat_id: int, viewer_id: int, bot: Bot, kruzhok: dict) -> bool:
    """Пытается показать кружок. Возвращает False, если он мёртв.

    ВАЖНО: раньше при мёртвом file_id бот писал «Этот кружок повреждён»
    и рекурсивно вызывал start_browsing — из-за этого в чат сыпалась
    длинная лента одинаковых ошибок, пока не кончались все битые записи.
    Теперь битая запись тихо удаляется, а перебор кандидатов делает
    вызывающая сторона (см. _serve_kruzhok).
    """
    video_id = kruzhok["video_id"]

    if not video_id or not video_id.startswith("DQAC"):
        logger.warning(
            "Невалидный video_id у кружка %s: %r", kruzhok["kruzhok_id"], video_id
        )
        await db.delete_kruzhok(kruzhok["kruzhok_id"], kruzhok["owner_id"])
        return False

    author = await db.get_user(kruzhok["owner_id"])
    display_name = get_user_display_name(author) if author else "Аноним"
    kb = await _kruzhok_kb(kruzhok["kruzhok_id"])
    video_emoji = _get_emoji_html(getattr(config, "icon_video", ""), "🎥")

    # Сначала пробуем отправить сам кружок: если file_id мёртв, пользователь
    # не увидит ни заголовка, ни сообщения об ошибке — просто следующий кружок.
    try:
        note = await bot.send_video_note(chat_id, video_id, reply_markup=kb)
    except Exception as e:
        logger.warning("Мёртвый file_id %s (кружок %s): %s",
                       video_id[:16], kruzhok["kruzhok_id"], e)
        await db.delete_kruzhok(kruzhok["kruzhok_id"], kruzhok["owner_id"])
        return False

    # Кружок ушёл — теперь можно списывать монеты и вести статистику
    await db.kruzhok_mark_viewed(viewer_id, kruzhok["kruzhok_id"])
    await db.gate_register_view(viewer_id)

    try:
        await bot.send_message(
            chat_id,
            f"{video_emoji} Кружок от пользователя\n"
            f"<tg-spoiler>{display_name}</tg-spoiler>",
            parse_mode="HTML",
            reply_to_message_id=note.message_id,
        )
    except Exception:
        await bot.send_message(
            chat_id,
            f"{video_emoji} Кружок от пользователя\n"
            f"<tg-spoiler>{display_name}</tg-spoiler>",
            parse_mode="HTML",
        )

    balance = await db.get_balance(viewer_id)
    coin_emoji = _get_emoji_html(config.icon_coin, "💰")
    await bot.send_message(
        chat_id,
        f"-{config.view_cost} {coin_emoji}\n"
        f"<i><b>Баланс</b></i>: {balance} {coin_emoji}",
        parse_mode="HTML",
    )

    await update_streak(viewer_id)
    return True


# Сколько битых кружков подряд перебираем, прежде чем сдаться.
# Защита от «бесконечной» ленты ошибок, если база забита мёртвыми file_id.
MAX_DEAD_ATTEMPTS = 15


async def _serve_kruzhok(user_id: int, bot: Bot, chat_id: int, user=None) -> None:
    """Общая точка показа кружка: подписка, монеты, перебор кандидатов.

    Монеты списываются ТОЛЬКО за реально показанный кружок — за битые записи
    пользователь больше не платит.
    """
    if await db.is_banned(user_id):
        await bot.send_message(chat_id, "Ты заблокирован.")
        return

    if await ensure_subscription(user_id, bot, chat_id, user=user):
        return

    balance = await db.get_balance(user_id)
    if balance < config.view_cost:
        await bot.send_message(
            chat_id,
            "💸 Недостаточно монет для просмотра!",
            reply_markup=_no_money_kb(),
        )
        return

    dead = 0
    for _ in range(MAX_DEAD_ATTEMPTS):
        kruzhok = await db.get_random_unseen_kruzhok(user_id)
        if kruzhok is None:
            await bot.send_message(
                chat_id, "Пока больше нет новых кружков. Загляни позже!"
            )
            return

        if not await db.try_charge(user_id, config.view_cost):
            await bot.send_message(
                chat_id,
                "💸 Недостаточно монет для просмотра!",
                reply_markup=_no_money_kb(),
            )
            return

        if await _send_kruzhok(chat_id, user_id, bot, kruzhok):
            return

        # Кружок оказался битым — возвращаем монету и берём следующий
        await db.add_coins(user_id, config.view_cost)
        dead += 1

    logger.error(
        "Пользователю %s подряд попалось %s мёртвых кружков — лента остановлена",
        user_id, dead,
    )
    await bot.send_message(
        chat_id,
        "Не удалось загрузить кружки. Мы уже чиним — загляни чуть позже.",
    )


async def start_browsing(user_id: int, bot: Bot, chat_id: int, user=None) -> None:
    await _serve_kruzhok(user_id, bot, chat_id, user=user)


async def _next_kruzhok_no_delay(user_id: int, bot: Bot, chat_id: int, user=None) -> None:
    await _serve_kruzhok(user_id, bot, chat_id, user=user)


async def send_next_anketa(user_id: int, bot: Bot, chat_id: int) -> None:
    if await db.is_banned(user_id):
        await bot.send_message(chat_id, "Ты заблокирован.")
        return

    profile = await db.get_random_unseen_anketa(user_id)
    if profile is None:
        await bot.send_message(chat_id, "Пока больше нет новых анкет. Загляни позже!")
        return

    display_name = profile.get('name') or "Пользователь"
    age = profile.get('age') or "?"
    bio = profile.get('bio') or ""
    gender = profile.get('gender') or ""

    gender_emoji = "♂️" if gender == "male" else "♀️" if gender == "female" else ""

    kruzhki_count = await db.kruzhok_count_for_owner(profile["user_id"])
    purchases_count = await db.get_profile_purchases_count(profile["user_id"])

    emoji_desc = _get_emoji_html(getattr(config, 'icon_emoji_desc', ''), "📌")
    emoji_price = _get_emoji_html(getattr(config, 'icon_emoji_price', ''), "🟢")
    emoji_bought = _get_emoji_html(getattr(config, 'icon_emoji_bought', ''), "🔵")
    emoji_circles = _get_emoji_html(getattr(config, 'icon_emoji_circles_author', ''), "💡")
    emoji_male = _get_emoji_html(getattr(config, 'icon_emoji_male', ''), "😍")
    emoji_info = _get_emoji_html(getattr(config, 'icon_emoji_info', ''), "📺")
    emoji_buy = _get_emoji_html(getattr(config, 'icon_emoji_buy', ''), "⏳")

    price = 40

    caption = (
        f"{gender_emoji} {display_name}, {age}\n\n"
        f"{emoji_desc} Описание: {bio or 'Нет описания'}\n"
        f"{emoji_price} Цена: {price} 🟣 · {price * 2}₽\n"
        f"{emoji_bought} Купили профиль: {purchases_count} раз\n\n"
        f"{emoji_circles} Кружков у автора: {kruzhki_count}\n"
        f"{emoji_male} Мужских: 0 · Женских: {kruzhki_count}\n\n"
        f"{emoji_info} <i>info: После покупки вам будут доступны все кружки этого пользователя</i>\n\n"
        f"{emoji_buy} <b>Купить кружки за {price} монет</b>"
    )

    buy_btn = InlineKeyboardButton(
        text=f"💰 Купить кружки за {price} монет",
        callback_data=f"buy_pack:{profile['user_id']}"
    )
    buy_btn.style = "primary"

    next_btn = InlineKeyboardButton(
        text="» Смотреть дальше",
        callback_data=f"next_anketa_{profile['user_id']}"
    )
    next_btn.style = "success"

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [buy_btn],
            [next_btn]
        ]
    )

    photo_id = profile.get("photo_id")
    if photo_id and is_valid_photo_id(photo_id):
        try:
            await bot.send_photo(
                chat_id,
                photo_id,
                caption=caption,
                reply_markup=keyboard,
                parse_mode="HTML"
            )
            return
        except Exception as e:
            logger.error(f"Ошибка отправки фото для анкеты {profile['user_id']}: {e}")
            await _clear_broken_photo(profile['user_id'])

    try:
        await bot.send_message(
            chat_id,
            caption,
            reply_markup=keyboard,
            parse_mode="HTML"
        )
    except Exception as e:
        logger.warning(f"Ошибка отправки с parse_mode=HTML: {e}")
        clean_text = strip_html(caption)
        await bot.send_message(
            chat_id,
            clean_text,
            reply_markup=keyboard
        )


# ========== УВЕДОМЛЕНИЯ О НОВЫХ КРУЖКАХ ==========

async def send_new_circle_notifications(bot: Bot) -> None:
    """Отправляет уведомления пользователям о новых кружках каждые 2 часа."""
    while True:
        try:
            users = await db.get_all_users()

            if not users:
                logger.info("Нет пользователей в базе, пропускаем уведомления")
                await asyncio.sleep(7200)
                continue

            # Список текстов для уведомлений
            notification_texts = [
                "там кое-что для тебя 😂😂😂",
                "смотри, что тебе прислали 😏",
                "эй, ответь уже 🥺",
                "тебе отправили новый кружок 🎥",
                "может познакомимся? 😊",
                "С тобой поделились новым кружком 🎬",
                "там кое-что интересное 👀",
                "не пропусти, там круто! 🔥"
            ]

            for user in users:
                user_id = user['user_id']

                # Проверяем, есть ли непросмотренные кружки
                unseen_count = await db.get_unseen_circles_count(user_id)

                if unseen_count > 0:
                    # Выбираем случайный текст
                    notification_text = random.choice(notification_texts)

                    # Создаем зеленую кнопку с премиум эмодзи
                    btn_emoji_id = getattr(config, 'icon_emoji_notification', '')

                    btn = InlineKeyboardButton(
                        text="Глянуть",
                        callback_data="start_browsing_from_notification"
                    )
                    btn.style = "success"  # Зеленая кнопка

                    # Добавляем премиум эмодзи на кнопку
                    if btn_emoji_id:
                        btn.icon_custom_emoji_id = btn_emoji_id

                    keyboard = InlineKeyboardMarkup(
                        inline_keyboard=[
                            [btn]
                        ]
                    )

                    try:
                        await bot.send_message(
                            user_id,
                            notification_text,
                            reply_markup=keyboard
                        )
                        logger.info(f"Отправлено уведомление пользователю {user_id}: '{notification_text}'")
                    except Exception as e:
                        logger.debug(f"Не удалось отправить уведомление пользователю {user_id}: {e}")

            logger.info("Уведомления отправлены, следующий цикл через 2 часа")
            await asyncio.sleep(7200)

        except Exception as e:
            logger.error(f"Ошибка в send_new_circle_notifications: {e}")
            await asyncio.sleep(300)


# ========== ОБРАБОТЧИКИ ==========

@router.message(F.text == "🎥 Смотреть кружки")
async def cmd_browse_kruzhki(message: Message, bot: Bot) -> None:
    await start_browsing(
        message.from_user.id, bot, message.chat.id, user=message.from_user
    )


# Старая лента анкет отключена: анкеты знакомств живут в handlers/dating.py
# (там анкета показывается кружком, а не фото).


@router.callback_query(F.data == "next_kruzhok")
async def cb_next_kruzhok(callback: CallbackQuery, bot: Bot) -> None:
    await safe_answer(callback)
    await _next_kruzhok_no_delay(
        callback.from_user.id, bot, callback.message.chat.id, user=callback.from_user
    )


@router.callback_query(F.data.startswith("next_anketa_"))
async def cb_next_anketa(callback: CallbackQuery, bot: Bot) -> None:
    await safe_answer(callback)
    target_id = int(callback.data.split("_")[2])
    viewer_id = callback.from_user.id
    await db.anketa_mark_viewed(viewer_id, target_id)
    await send_next_anketa(viewer_id, bot, callback.message.chat.id)


@router.callback_query(F.data == "start_browsing_from_notification")
async def cb_start_browsing_from_notification(callback: CallbackQuery, bot: Bot) -> None:
    await safe_answer(callback)
    try:
        await callback.message.delete()
    except Exception:
        pass
    await start_browsing(
        callback.from_user.id, bot, callback.message.chat.id, user=callback.from_user
    )


@router.callback_query(F.data == "go_shop")
async def cb_go_shop(callback: CallbackQuery) -> None:
    await safe_answer(callback)
    from handlers.shop import show_shop
    await show_shop(callback.message)


@router.callback_query(F.data == "go_tasks")
async def cb_go_tasks(callback: CallbackQuery) -> None:
    await safe_answer(callback)
    from handlers.tasks import show_tasks
    await show_tasks(callback.message)


@router.callback_query(F.data == "retry_browse")
async def cb_retry_browse(callback: CallbackQuery, bot: Bot) -> None:
    await safe_answer(callback)
    try:
        await callback.message.delete()
    except Exception:
        pass
    await start_browsing(callback.from_user.id, bot, callback.message.chat.id)


@router.callback_query(F.data == "check_subscription")
async def cb_check_subscription(callback: CallbackQuery, bot: Bot) -> None:
    """Проверка подписки на собственные каналы бота (CHANNELS из .env).

    Список каналов здесь фиксированный, поэтому просто перепроверяем его.
    При неудаче сообщение не перерисовываем - показываем алерт с названиями
    каналов, на которые пользователь ещё не подписался.
    """
    # Отвечаем сразу: проверка нескольких каналов может занять секунды,
    # а Telegram ждёт ответа на callback ограниченное время.
    await safe_answer(callback, "Проверяю...")

    user_id = callback.from_user.id
    not_subscribed = []

    for channel in config.channels:
        try:
            member = await bot.get_chat_member(channel['id'], user_id)
            if member.status not in ['member', 'administrator', 'creator']:
                not_subscribed.append(channel['name'])
        except Exception as e:
            logger.warning("Ошибка проверки подписки на %s: %s", channel['id'], e)
            not_subscribed.append(channel['name'])

    if not_subscribed:
        await safe_answer(
            callback,
            "❌ Вы не подписались на каналы:\n"
            + "\n".join("• " + name for name in not_subscribed)
            + "\n\nПодпишитесь и нажмите «Проверить подписку» ещё раз.",
            show_alert=True,
        )
        return

    # Проверка пройдена: снимаем блокировку и включаем таймаут на 24ч
    await db.gate_mark_passed(user_id)

    try:
        await callback.message.delete()
    except Exception:
        pass

    awarded = await db.complete_task(user_id, "subscribe_channels", 2)
    if awarded:
        try:
            await bot.send_message(user_id, "✅ Задание «Подписаться на каналы» выполнено! +2 монеты")
        except Exception:
            pass

    await _next_kruzhok_no_delay(user_id, bot, callback.message.chat.id, user=callback.from_user)


@router.callback_query(F.data == "subgram_check")
async def cb_subgram_check(callback: CallbackQuery, bot: Bot) -> None:
    """Юзер нажал 'Проверить подписку' на блоке SubGram.

    ВАЖНО: если подписка ещё не выполнена, мы НЕ запрашиваем у SubGram новый
    список спонсоров и не перерисовываем сообщение. Раньше именно из-за этого
    каналы менялись при каждом нажатии, и подписаться было невозможно -
    пользователь гонялся за постоянно новым набором. Теперь сообщение остаётся
    нетронутым, и проверяются те же каналы, что были показаны с самого начала.
    """
    await safe_answer(callback, "Проверяю...")
    user_id = callback.from_user.id
    chat_id = callback.message.chat.id

    if await _subgram_is_clear(user_id, chat_id, user=callback.from_user):
        await gate_passed_and_continue(
            user_id, bot, chat_id, message=callback.message, user=callback.from_user
        )
        return

    await safe_answer(
        callback,
        "❌ Вы подписались не на все каналы.\n\n"
        "Подпишитесь на каналы из сообщения выше и нажмите «Проверить подписку» ещё раз.",
        show_alert=True,
    )


@router.callback_query(F.data == "botohub_check")
async def cb_botohub_check(callback: CallbackQuery, bot: Bot) -> None:
    """Юзер нажал 'Проверить подписку' на блоке BotoHub.

    Как и в SubGram: при неудачной проверке список ссылок НЕ обновляется,
    сообщение остаётся прежним.
    """
    await safe_answer(callback, "Проверяю...")
    user_id = callback.from_user.id
    chat_id = callback.message.chat.id

    if await _botohub_is_clear(user_id):
        await gate_passed_and_continue(
            user_id, bot, chat_id, message=callback.message, user=callback.from_user
        )
        return

    await safe_answer(
        callback,
        "❌ Вы подписались не на все каналы.\n\n"
        "Подпишитесь на каналы из сообщения выше и нажмите «Проверить подписку» ещё раз.",
        show_alert=True,
    )


@router.callback_query(F.data == "already_subscribed")
async def cb_already_subscribed(callback: CallbackQuery) -> None:
    await safe_answer(callback, "Вы уже подписаны на этот канал!")


@router.callback_query(F.data == "gate_recheck")
async def cb_gate_recheck(callback: CallbackQuery, bot: Bot) -> None:
    """Перепроверка подписки с напоминания «Доступ закрыт».

    Проверяется ТОЛЬКО тот источник, который показал блок изначально, и ровно
    те каналы, что пользователь увидел в первый раз. Новый блок с другими
    каналами здесь не отправляется - раньше именно это и приводило к тому,
    что после нажатия «Проверить подписку» всплывало ещё одно сообщение
    с новым набором каналов.
    """
    await safe_answer(callback, "Проверяю...")
    user_id = callback.from_user.id
    chat_id = callback.message.chat.id

    result = await recheck_frozen_gate(user_id, bot, chat_id, user=callback.from_user)

    if result is True:
        try:
            await callback.message.delete()
        except Exception:
            pass
        await db.gate_mark_passed(user_id)
        await callback.message.answer("✅ Подписка подтверждена! Продолжаем просмотр.")
        await _next_kruzhok_no_delay(user_id, bot, chat_id, user=callback.from_user)
        return

    if result is False:
        # Не подписан. Никаких новых сообщений: блок с каналами уже висит в чате,
        # показываем только всплывающий алерт. Копия блока отправится, только
        # если исходного сообщения в базе нет вообще.
        await safe_answer(
            callback,
            "❌ Вы подписались не на все каналы.\n\n"
            "Подпишитесь на каналы из блока подписки выше и нажмите "
            "«Проверить подписку» ещё раз.",
            show_alert=True,
        )
        await _resend_frozen_gate(bot, chat_id, user_id, only_if_missing=True)
        return

    # Неизвестно, кто показывал блок (например, база пересоздавалась) -
    # делаем полную проверку с нуля.
    blocked = await ensure_subscription(
        user_id, bot, chat_id, user=callback.from_user, force_check=True
    )
    if blocked:
        return

    try:
        await callback.message.delete()
    except Exception:
        pass

    await callback.message.answer("✅ Подписка подтверждена! Продолжаем просмотр.")
    await _next_kruzhok_no_delay(user_id, bot, chat_id, user=callback.from_user)


@router.callback_query(F.data == "disable_ads")
async def cb_disable_ads(callback: CallbackQuery, bot: Bot) -> None:
    user_id = callback.from_user.id
    cost = 50

    balance = await db.get_balance(user_id)
    if balance < cost:
        await safe_answer(
            callback,
            "Недостаточно монет! Нужно " + str(cost) + " монет.\n"
                                                       "Ваш баланс: " + str(balance),
            show_alert=True
        )
        return

    if not await db.try_charge(user_id, cost):
        await safe_answer(callback, "Ошибка списания монет!", show_alert=True)
        return

    until = int(time.time()) + 86400
    await db.set_ads_disabled(user_id, until)
    # Реклама отключена - снимаем блокировку обязательной подписки
    await db.gate_clear_pending(user_id)

    await safe_answer(callback, "Реклама отключена на 1 день!", show_alert=True)
    try:
        await callback.message.delete()
    except Exception:
        pass

    coin_emoji = _get_emoji_html(config.icon_coin, "💰")
    await callback.message.answer(
        coin_emoji + " Реклама отключена до " + time.ctime(until) + "\n"
                                                                    "Продолжайте просмотр!",
        parse_mode="HTML"
    )

    await _next_kruzhok_no_delay(user_id, bot, callback.message.chat.id)


# ===== ПОКУПКА КРУЖКОВ ЗА 40 МОНЕТ =====

@router.callback_query(F.data.startswith("buy_pack:"))
async def cb_buy_pack(callback: CallbackQuery, bot: Bot) -> None:
    target_id = int(callback.data.split(":")[1])
    buyer_id = callback.from_user.id
    cost = 40

    balance = await db.get_balance(buyer_id)
    if balance < cost:
        await safe_answer(
            callback,
            f"❌ Недостаточно монет! Нужно {cost} монет.\n"
            f"💰 Твой баланс: {balance}",
            show_alert=True
        )
        return

    if not await db.try_charge(buyer_id, cost):
        await safe_answer(callback, "❌ Ошибка списания монет!", show_alert=True)
        return

    await db.unlock_circles(buyer_id, target_id)
    await db.anketa_mark_viewed(buyer_id, target_id)

    await safe_answer(callback, "✅ Доступ к кружкам пользователя открыт!", show_alert=True)

    await callback.message.answer(
        "✅ <b>Доступ к кружкам пользователя открыт!</b>\n\n"
        "Теперь вы можете просматривать все кружки этого пользователя.\n"
        "Нажмите «Смотреть кружки», чтобы начать просмотр.",
        parse_mode="HTML"
    )

    await start_browsing(buyer_id, bot, callback.message.chat.id)


# ===== ЛАЙКИ/ДИЗЛАЙКИ =====

async def _notify_like_owner(bot: Bot, kruzhok_id: int, viewer_id: int) -> None:
    """Фоновая задача: наградить (если включено) и уведомить владельца кружка.

    Вынесена в фон, потому что отправка сообщения владельцу может упереться
    во флуд-лимиты Telegram и занять секунды. Раньше пользователь всё это время
    ждал ответа на нажатие, а callback успевал протухнуть
    ("query is too old and response timeout expired").
    """
    try:
        owner_id = await _find_owner(kruzhok_id)
        if not owner_id or owner_id == viewer_id:
            return

        # Монеты за лайк по умолчанию НЕ начисляются (LIKE_REWARD=0 в .env).
        # Если захочешь вернуть награду - поставь LIKE_REWARD=5.
        reward = max(0, config.like_reward)
        if reward:
            await db.add_coins(owner_id, reward)

        if not config.like_notify:
            return

        text = "❤️ Кто-то поставил лайк на твой кружок!"
        if reward:
            text += f" +{reward} монет"

        try:
            await bot.send_message(owner_id, text)
        except Exception as e:
            logger.debug("Не удалось уведомить владельца %s о лайке: %s", owner_id, e)
    except Exception as e:
        logger.error("Ошибка в фоновой задаче уведомления о лайке: %s", e)


@router.callback_query(F.data.startswith("like:") | F.data.startswith("dislike:"))
async def cb_reaction(callback: CallbackQuery, bot: Bot) -> None:
    reaction_type, kruzhok_id_str = callback.data.split(":")
    kruzhok_id = int(kruzhok_id_str)
    reaction = "like" if reaction_type == "like" else "dislike"

    # Отвечаем СРАЗУ: у Telegram жёсткий таймаут на ответ по callback query.
    await safe_answer(callback, "Лайк!" if reaction == "like" else "Дизлайк!")

    # is_new = True только если реакция реально изменилась. Раньше уведомление
    # владельцу уходило на КАЖДОЕ нажатие - отсюда и был спам "+5 монет".
    is_new = await db.set_reaction(callback.from_user.id, kruzhok_id, reaction)

    kb = await _kruzhok_kb(kruzhok_id)
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        # "message is not modified" и прочее - счётчик не изменился, это норма
        pass

    if reaction == "like" and is_new:
        asyncio.create_task(
            _notify_like_owner(bot, kruzhok_id, callback.from_user.id)
        )


# ===== УЗНАТЬ АВТОРА (50 МОНЕТ) С ПОДТВЕРЖДЕНИЕМ =====

@router.callback_query(F.data.startswith("reveal:"))
async def cb_reveal_author(callback: CallbackQuery, bot: Bot) -> None:
    kruzhok_id = int(callback.data.split(":")[1])
    viewer_id = callback.from_user.id
    cost = 50

    owner_id = await _find_owner(kruzhok_id)
    if owner_id is None:
        await safe_answer(callback, "Кружок не найден.", show_alert=True)
        return

    # Проверяем, не раскрывал ли уже
    if await db.is_author_revealed(viewer_id, owner_id):
        owner = await db.get_user(owner_id)
        if owner:
            username = owner.get('username')
            if username:
                await safe_answer(
            callback,
                    f"👤 Контакт автора: @{username}",
                    show_alert=True
                )
            else:
                await safe_answer(
            callback,
                    f"❌ У автора не задан username",
                    show_alert=True
                )
        else:
            await safe_answer(callback, "Автор не найден", show_alert=True)
        return

    # Проверяем баланс
    balance = await db.get_balance(viewer_id)
    if balance < cost:
        await safe_answer(
            callback,
            f"❌ Недостаточно монет! Нужно {cost} монет.\n"
            f"💰 Твой баланс: {balance}",
            show_alert=True
        )
        return

    # Предупреждение о снятии монет
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Подтвердить",
                    callback_data=f"confirm_reveal:{kruzhok_id}"
                ),
                InlineKeyboardButton(
                    text="❌ Отмена",
                    callback_data="next_kruzhok"
                )
            ]
        ]
    )

    await callback.message.answer(
        f"⚠️ <b>Подтверждение</b>\n\n"
        f"Вы уверены, что хотите узнать автора?\n"
        f"С вашего баланса будет списано <b>{cost} монет</b>.\n\n"
        f"💰 Твой баланс: {balance} монет",
        reply_markup=keyboard,
        parse_mode="HTML"
    )
    await safe_answer(callback)


@router.callback_query(F.data.startswith("confirm_reveal:"))
async def cb_confirm_reveal(callback: CallbackQuery, bot: Bot) -> None:
    kruzhok_id = int(callback.data.split(":")[1])
    viewer_id = callback.from_user.id
    cost = 50

    owner_id = await _find_owner(kruzhok_id)
    if owner_id is None:
        await safe_answer(callback, "Кружок не найден.", show_alert=True)
        return

    # Проверяем баланс
    balance = await db.get_balance(viewer_id)
    if balance < cost:
        await safe_answer(
            callback,
            f"❌ Недостаточно монет! Нужно {cost} монет.\n"
            f"💰 Твой баланс: {balance}",
            show_alert=True
        )
        return

    # Списываем монеты
    if not await db.try_charge(viewer_id, cost):
        await safe_answer(callback, "❌ Ошибка списания монет!", show_alert=True)
        return

    # Записываем, что пользователь раскрыл автора
    await db.reveal_author(viewer_id, owner_id)

    # Получаем данные автора
    owner = await db.get_user(owner_id)
    if owner:
        username = owner.get('username')
        name = owner.get('name') or "Пользователь"

        emoji_contact = _get_emoji_html(getattr(config, 'icon_emoji_contact', ''), "👤")
        emoji_coin = _get_emoji_html(getattr(config, 'icon_emoji_coin', ''), "💰")

        if username:
            await callback.message.answer(
                f"{emoji_contact} <b>Контакт автора:</b>\n"
                f"<a href='https://t.me/{username}'>{name} (@{username})</a>\n\n"
                f"{emoji_coin} Снято {cost} монет",
                parse_mode="HTML"
            )
            await safe_answer(
            callback,
                f"✅ Контакт автора: @{username}",
                show_alert=True
            )
        else:
            await safe_answer(
            callback,
                f"❌ У автора не задан username\n"
                f"ID: {owner_id}",
                show_alert=True
            )
    else:
        await safe_answer(callback, "Автор не найден", show_alert=True)

    # Удаляем сообщение с подтверждением
    try:
        await callback.message.delete()
    except Exception:
        pass


# ===== КРУЖКИ ПОЛЬЗОВАТЕЛЯ (ПЛАТНО, 40 МОНЕТ) =====

@router.callback_query(F.data.startswith("more:"))
async def cb_more_from_owner(callback: CallbackQuery, bot: Bot) -> None:
    kruzhok_id = int(callback.data.split(":")[1])
    viewer_id = callback.from_user.id
    owner_id = await _find_owner(kruzhok_id)

    if owner_id is None:
        await safe_answer(callback, "Не найдено.", show_alert=True)
        return

    # Проверяем, купил ли пользователь доступ к кружкам этого автора
    is_unlocked = await db.is_circles_unlocked(viewer_id, owner_id)

    if not is_unlocked:
        # Если не купил - предлагаем купить за 40 монет
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(
                    text="💰 Купить доступ за 40 монет",
                    callback_data=f"buy_pack:{owner_id}"
                )],
                [InlineKeyboardButton(
                    text="❌ Отмена",
                    callback_data="next_kruzhok"
                )]
            ]
        )

        await callback.message.answer(
            "🔒 <b>Доступ к кружкам этого пользователя закрыт</b>\n\n"
            "Купите доступ за 40 монет, чтобы просматривать все кружки этого автора.\n\n"
            f"💰 Ваш баланс: {await db.get_balance(viewer_id)} монет",
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        await safe_answer(callback)
        return

    # Если доступ уже куплен - показываем кружки
    others = await db.get_other_kruzhki_by_owner(owner_id, kruzhok_id)
    if not others:
        await safe_answer(callback, "У этого пользователя пока нет других кружков.", show_alert=True)
        return

    await safe_answer(callback)
    next_one = others[0]
    kb = await _kruzhok_kb(next_one["kruzhok_id"])

    author = await db.get_user(owner_id)
    display_name = get_user_display_name(author) if author else "Аноним"

    await bot.send_message(
        callback.message.chat.id,
        "Кружок от пользователя\n" + display_name
    )

    await bot.send_video_note(
        callback.message.chat.id,
        next_one["video_id"],
        reply_markup=kb
    )


@router.callback_query(F.data.startswith("anketa_like:"))
async def cb_anketa_like(callback: CallbackQuery, bot: Bot) -> None:
    target_id = int(callback.data.split(":")[1])
    await safe_answer(callback, "Отправлено!")
    try:
        await bot.send_message(target_id, "Кому-то понравилась твоя анкета!")
    except Exception:
        pass


# Алиасы для обратной совместимости с common.py
_start_browsing = start_browsing
_send_next_anketa = send_next_anketa