"""VIP за личную реферальную ссылку в био Telegram и подписку."""
import asyncio
import logging
import re
import time

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup,
    LinkPreviewOptions, Message, User,
)

import db
import economy
from keyboards import BTN_TASKS

router = Router(name="tasks")
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")
logger = logging.getLogger(__name__)

BIO_CHECK_INTERVAL = 5 * 60
MAX_CHECK_GAP = 15 * 60
NEWS_CHANNEL = "@kruzhook_news"
NEWS_CHANNEL_URL = f"https://t.me/{NEWS_CHANNEL[1:]}"
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


def _referral_link(username: str, user_id: int) -> str:
    return f"https://t.me/{username}?start={user_id}"


async def _check_progress(
    bot: Bot, user_id: int, link: str, *, interactive: bool = False
) -> tuple[int | None, bool | None, bool]:
    chat = await bot.get_chat(user_id, request_timeout=10)
    found = re.search(rf"(?<![\w/@.:-]){re.escape(link)}(?=$|[\s.,!?;:)\]}}»>])", chat.bio or "")
    checked_at = int(time.time())
    since = await db.record_ref_bio_check(user_id, bool(found), checked_at, MAX_CHECK_GAP)
    due = since is not None and checked_at - since >= economy.DAY
    subscribed = None
    if interactive or due:
        try:
            member = await bot.get_chat_member(NEWS_CHANNEL, user_id, request_timeout=10)
        except (TelegramAPIError, TimeoutError) as exc:
            logger.warning("Не удалось проверить подписку на %s: %s", NEWS_CHANNEL, str(exc) or type(exc).__name__)
        else:
            subscribed = member.status in {"member", "administrator", "creator"}
    awarded = due and subscribed is True and (await economy.claim_tasks_reward(user_id, checked_at)) is not None
    return since, subscribed, awarded


async def show_tasks(message: Message, user: User) -> None:
    user_id = user.id
    await db.get_or_create_user(user_id, user.username)
    heading = "🎯 <b>Задания</b>\n\n⭐ <b>24 часа VIP</b> за два шага. Награда выдаётся один раз."
    if await economy.has_claimed_tasks_reward(user_id):
        await message.answer("🎯 <b>Задания</b>\n\n✅ Награда за задания уже получена.", parse_mode="HTML")
        return

    link = _referral_link((await message.bot.me()).username, user_id)
    bio_status = "Проверка био временно недоступна."
    channel_status = ""
    try:
        since, subscribed, awarded = await _check_progress(message.bot, user_id, link, interactive=True)
    except (TelegramAPIError, TimeoutError):
        logger.info("Не удалось прочитать био для задания")
    else:
        if awarded:
            await message.answer("🎯 <b>Задания</b>\n\n✅ Начислены 24 часа VIP!", parse_mode="HTML")
            return
        if since is None:
            bio_status = "Добавь ссылку и нажми «Проверить задания», чтобы начать отсчёт."
        else:
            remaining = economy.DAY - (int(time.time()) - since)
            if remaining > 0:
                hours, minutes = divmod((remaining + 59) // 60, 60)
                bio_status = f"⏳ Осталось {hours} ч {minutes:02d} мин."
            else:
                bio_status = "✅ Ссылка в био уже 24 часа."
        if subscribed is not None:
            channel_status = "\n✅ Подписка подтверждена." if subscribed else "\nПодпишись на новости бота."

    text = (
        f"{heading}\n\n"
        "🔗 <b>1. Оставь личную ссылку в био Telegram на 24 часа</b>\n"
        f"<code>{link}</code>\n{bio_status}\n\n"
        f"📣 <b>2. Подпишись на «Кругляш Новости»</b>{channel_status}"
    )
    buttons = [
        [InlineKeyboardButton(text="Скопировать ссылку", copy_text=CopyTextButton(text=link))],
        [InlineKeyboardButton(text="Кругляш Новости", url=NEWS_CHANNEL_URL)],
        [InlineKeyboardButton(text="Проверить задания", callback_data="tasks:check")],
    ]
    await message.answer(
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML",
        link_preview_options=NO_PREVIEW,
    )


@router.message(Command("tasks"))
@router.message(F.text.in_({BTN_TASKS, "🎯 Задания"}))
async def tasks_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    await show_tasks(message, message.from_user)


@router.callback_query(F.data.in_({"tasks:check", "tasks:claim", "tasks:refresh", "go_tasks"}))
async def tasks_action(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if not isinstance(callback.message, Message):
        return
    await state.clear()
    await show_tasks(callback.message, callback.from_user)
    if callback.data != "go_tasks":
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except TelegramAPIError:
            pass


async def _monitor_user(bot: Bot, dp: Dispatcher, username: str, user_id: int) -> None:
    # Та же блокировка, что у ручной проверки, чтобы ответы Telegram не перезаписывали друг друга.
    key = dp.fsm.get_context(bot=bot, chat_id=user_id, user_id=user_id).key
    try:
        async with dp.fsm.events_isolation.lock(key=key):
            if await economy.has_claimed_tasks_reward(user_id):
                return
            _, _, awarded = await _check_progress(bot, user_id, _referral_link(username, user_id))
        if awarded:
            await bot.send_message(user_id, "✅ Задания выполнены. Начислены 24 часа VIP!")
    except (TelegramAPIError, TimeoutError) as exc:
        logger.warning("Не удалось проверить задание или уведомить пользователя %s: %s", user_id, type(exc).__name__)


async def monitor_referral_bios(bot: Bot, dp: Dispatcher) -> None:
    while True:
        try:
            due = await db.pending_ref_bio_checks(int(time.time()) - BIO_CHECK_INTERVAL)
            if due:
                username = (await bot.me()).username
                for i in range(0, len(due), 8):
                    await asyncio.gather(*(_monitor_user(bot, dp, username, uid) for uid in due[i:i + 8]))
                    await asyncio.sleep(1)
        except Exception:
            logger.exception("Ошибка фоновой проверки заданий")
        await asyncio.sleep(30)
