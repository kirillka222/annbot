import asyncio
import html
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

import dating_db
import db
from config import config
from keyboards import MAIN_MENU, SLEEP_MENU

logger = logging.getLogger(__name__)
router = Router(name="common")


def get_premium_emoji(emoji_id: str, fallback: str = "•") -> str:
    """Возвращает HTML-тег для премиум эмодзи по ID."""
    if emoji_id and emoji_id.isdigit():
        return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'
    return fallback


WELCOME_EMOJI = get_premium_emoji(getattr(config, 'icon_emoji_welcome', ''), "❤️")
USER_EMOJI = get_premium_emoji(getattr(config, 'icon_emoji_user_greeting', ''), "🎥")
COIN_EMOJI = get_premium_emoji(getattr(config, 'icon_emoji_coin', ''), "💬")
HEART_EMOJI = get_premium_emoji(getattr(config, 'icon_emoji_like', ''), "❤️")
ARROW_EMOJI = get_premium_emoji(getattr(config, 'icon_emoji_arrow', ''), "👉")

# Приветствие для новичка — сразу ведёт в мастер анкеты
WELCOME_NEW = (
    f"<b>{WELCOME_EMOJI} Привет, {{name}}!</b>\n\n"
    f"Это знакомства, где вместо фото — <b>кружок</b>.\n\n"
    f"<i>{USER_EMOJI} Записываешь короткое круглое видео вместо фото</i>\n"
    f"<i>{COIN_EMOJI} Смотришь такие же живые анкеты других</i>\n"
    f"<i>{HEART_EMOJI} Ставишь ❤️ — при взаимной симпатии бот даст контакт</i>\n\n"
    f"<b>Живое видео цепляет сильнее фото. Вот пара анкет прямо сейчас {ARROW_EMOJI}</b>"
)


# Приветствие для тех, у кого анкета уже есть.
# Про входящие лайки здесь намеренно молчим: они показываются в самой ленте
# первыми, а строка со счётчиком путала — люди шли за ней в «Мои симпатии»,
# где лежат только состоявшиеся взаимные.
WELCOME_BACK = (
    f"<b>{WELCOME_EMOJI} С возвращением, {{name}}!</b>\n\n"
    f"Выбери, что делаем дальше 👇"
)


# ==========================================================================
# АВТО-ПОКАЗ (оставлен для совместимости с ActivityMiddleware)
# ==========================================================================

AUTO_SHOW_DELAY = 10

_pending_auto_show: dict[int, asyncio.Task] = {}


def cancel_pending_auto_show(user_id: int) -> None:
    """Отменяет отложенную задачу для пользователя, если она есть.

    Раньше по таймеру автоматически показывался первый кружок. Сейчас новичок
    сразу попадает в мастер анкеты, поэтому механизм не используется, но
    функция остаётся: её вызывает ActivityMiddleware.
    """
    task = _pending_auto_show.pop(user_id, None)
    if task is not None and not task.done():
        task.cancel()


# ==========================================================================
# /START
# ==========================================================================

async def _greet(message: Message, state: FSMContext, bot: Bot) -> None:
    """Общая логика приветствия: новичка ведём в анкету, остальных — в меню."""
    user_id = message.from_user.id
    name = message.from_user.first_name or "друг"

    profile = await dating_db.get_profile(user_id)
    has_anketa = bool(
        profile and profile.get("anketa_done") and profile.get("video_note_id")
    )

    if not has_anketa:
        await message.answer(WELCOME_NEW.format(name=name), parse_mode="HTML")

        # Первая демо-анкета придёт через 10 секунд — пусть человек успеет
        # прочитать приветствие. Запускаем фоном, чтобы не держать хендлер.
        from handlers.dating import onboarding_flow

        asyncio.create_task(onboarding_flow(bot, message.chat.id, user_id))
        return

    keyboard = MAIN_MENU if profile.get("is_active") else SLEEP_MENU
    await message.answer(
        WELCOME_BACK.format(name=name),
        reply_markup=keyboard,
        parse_mode="HTML",
    )


@router.message(CommandStart(deep_link=True))
async def cmd_start_ref(
    message: Message, command: CommandObject, state: FSMContext, bot: Bot
) -> None:
    payload = command.args or ""
    referrer_id = (
        int(payload) if payload.isdigit() and int(payload) != message.from_user.id else None
    )

    existing = await db.get_user(message.from_user.id)
    await db.get_or_create_user(
        message.from_user.id, message.from_user.username, referrer_id
    )

    if existing is None and referrer_id is not None:
        awarded = await db.complete_task(referrer_id, "invite_friend", 3)
        if awarded:
            try:
                await bot.send_message(
                    referrer_id,
                    "🤝 По твоей ссылке пришёл новый пользователь!",
                )
            except Exception:
                pass

    await db.log_bot_start(message.from_user.id, is_new=existing is None)
    await db.mark_started(message.from_user.id)

    await _greet(message, state, bot)


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, bot: Bot) -> None:
    existing = await db.get_user(message.from_user.id)
    await db.get_or_create_user(message.from_user.id, message.from_user.username)

    await db.log_bot_start(message.from_user.id, is_new=existing is None)
    await db.mark_started(message.from_user.id)

    await _greet(message, state, bot)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "<b>Как работает бот</b>\n\n"
        "1️⃣ Смотреть анкеты — лента: сначала кружок, под ним описание.\n"
        "   ❤️ — нравится, 👎 — дальше, 💤 — закончить, ⚠️ — жалоба.\n"
        "   Можно просто написать текст — он уйдёт вместе с лайком.\n\n"
        "2️⃣ Моя анкета — посмотреть и изменить свою, перезаписать кружок.\n"
        "3️⃣ Мои симпатии — взаимные лайки и контакты.\n"
        "⭐ Премиум — безлимит анкет, буст и другие плюшки.\n"
        "4️⃣ Отдохнуть — временно скрыть анкету.\n\n"
        "Новая анкета проходит модерацию — обычно 1–24 часа.\n\n"
        "Команды: /anketa — заполнить заново, /testanketa — посмотреть "
        "свою анкету глазами других, /search — лента, "
        "/me — моя анкета, /matches — симпатии, /menu — меню.",
        reply_markup=MAIN_MENU,
        parse_mode="HTML",
    )


@router.message(F.text == "⬅️ Назад в меню")
@router.message(F.text == "Назад в меню")
@router.message(F.text == "» Назад в меню")
async def back_to_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    cancel_pending_auto_show(message.from_user.id)
    await message.answer("Главное меню:", reply_markup=MAIN_MENU)


# ==========================================================================
# ОСТАЛЬНЫЕ ПУНКТЫ МЕНЮ
# ==========================================================================

@router.message(F.text == "🎯 Задания")
@router.message(F.text == "Задания")
@router.message(Command("tasks"))
async def cmd_tasks_from_menu(message: Message) -> None:
    from handlers.tasks import show_tasks

    await show_tasks(message)


@router.message(F.text == "Премиум")
@router.message(F.text == "⭐ Премиум")
@router.message(F.text == "🛒 Магазин")
@router.message(F.text == "Магазин")
async def cmd_premium_from_menu(message: Message) -> None:
    """Вкладка магазина теперь показывает премиум-подписку, а не монеты."""
    from handlers.premium import show_premium

    await show_premium(message)


@router.message(F.text == "Профиль")
@router.message(Command("profile"))
async def cmd_profile_from_menu(message: Message, bot: Bot) -> None:
    from handlers.profile import show_profile

    await show_profile(message, bot)


# Старый режим «просто кружки». По умолчанию выключен (ENABLE_CIRCLES_FEED),
# потому что основной сценарий теперь - анкеты знакомств.
@router.message(F.text == "🎥 Смотреть кружки")
@router.message(Command("browse"))
async def cmd_browse_from_menu(message: Message, bot: Bot) -> None:
    if not config.enable_circles_feed:
        await message.answer(
            "Этот раздел отключён. Смотри анкеты — там кружки живут внутри "
            "анкет 👇",
            reply_markup=MAIN_MENU,
        )
        return

    from handlers.browse import start_browsing

    await start_browsing(
        message.from_user.id, bot, message.chat.id, user=message.from_user
    )