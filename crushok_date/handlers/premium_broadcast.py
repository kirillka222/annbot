"""Админская рассылка рекомендаций из ленты."""

import asyncio
import logging
import sqlite3
import time
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ChatMemberUpdated, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

import dating_db
from config import config
from handlers.dating import send_html, send_profile_card
from handlers.premium import build_premium_text, premium_kb

logger = logging.getLogger(__name__)
router = Router(name="premium_broadcast")

MEDIA_DIR = Path(__file__).resolve().parents[1] / "media" / "premium"
CAPTION = "💫 Ты понравился девушке, показать?"
COVERS = (
    "broadcast-cover-6.jpg",
    "broadcast-cover-2.jpg",
    "broadcast-cover-3.jpg",
)

_pending: dict[int, tuple[int, str]] = {}
_send_lock = asyncio.Lock()


def _recipient_keyboard(*, later: bool = True) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="ПОКАЗАТЬ", callback_data="vipmail:show")]]
    if later:
        rows.append([InlineKeyboardButton(text="Посмотреть позже", callback_data="vipmail:later")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _private_for(message: Message, user_id: int) -> bool:
    return message.chat.type == "private" and message.chat.id == user_id


@router.my_chat_member(
    F.chat.type == "private",
    F.new_chat_member.status.in_({ChatMemberStatus.MEMBER, ChatMemberStatus.KICKED, ChatMemberStatus.LEFT}),
)
async def track_bot_block(update: ChatMemberUpdated) -> None:
    await dating_db.set_bot_blocked(update.chat.id, update.new_chat_member.status != ChatMemberStatus.MEMBER)


@router.message(Command("vipmail"))
async def preview_broadcast(message: Message, command: CommandObject) -> None:
    admin_id = message.from_user.id
    if admin_id not in config.admin_ids or not _private_for(message, admin_id):
        return
    if _send_lock.locked():
        await message.answer("Рассылка уже идёт.")
        return

    variant = (command.args or "mix").strip().lower()
    if variant not in {"1", "2", "3", "mix"}:
        await message.answer("Выбери вариант: /vipmail 1, /vipmail 2, /vipmail 3 или /vipmail mix.")
        return

    index = 0 if variant == "mix" else int(variant) - 1
    covers = COVERS if variant == "mix" else (COVERS[index],)
    if not all((MEDIA_DIR / name).is_file() for name in covers):
        await message.answer("Не найдена обложка рассылки.")
        return
    audience = await dating_db.male_broadcast_recipient_ids()
    mode = "три варианта по очереди" if variant == "mix" else f"вариант {variant}"
    preview = await message.answer_photo(
        FSInputFile(MEDIA_DIR / COVERS[index]),
        caption=(
            f"<b>Предпросмотр · {mode}</b>\n\n{CAPTION}\n\n"
            f"Парней в списке рассылки: <b>{len(audience)}</b>."
        ),
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Отправить рассылку", callback_data="vipmail:send"),
            InlineKeyboardButton(text="Отмена", callback_data="vipmail:cancel"),
        ]]),
    )
    _pending[admin_id] = preview.message_id, variant


async def _send_photo(bot: Bot, user_id: int, photo: str | FSInputFile) -> Message:
    options = {
        "caption": CAPTION,
        "parse_mode": "HTML",
        "reply_markup": _recipient_keyboard(),
        "disable_notification": True,
    }
    try:
        return await bot.send_photo(user_id, photo, **options)
    except TelegramRetryAfter as exc:
        await asyncio.sleep(exc.retry_after + 1)
        return await bot.send_photo(user_id, photo, **options)


@router.callback_query(F.data.in_({"vipmail:send", "vipmail:cancel"}))
async def confirm_broadcast(callback: CallbackQuery, bot: Bot) -> None:
    admin_id, message = callback.from_user.id, callback.message
    if admin_id not in config.admin_ids or not isinstance(message, Message) or not _private_for(message, admin_id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    pending = _pending.get(admin_id)
    if pending is None or pending[0] != message.message_id:
        await callback.answer("Предпросмотр устарел. Открой /vipmail заново.", show_alert=True)
        return
    if callback.data == "vipmail:cancel":
        _pending.pop(admin_id)
        await callback.answer("Рассылка отменена.")
        await message.edit_reply_markup(reply_markup=None)
        return
    if _send_lock.locked():
        await callback.answer("Рассылка уже идёт.", show_alert=True)
        return

    async with _send_lock:
        _pending.pop(admin_id)
        await callback.answer("Рассылка запущена.")
        await message.edit_reply_markup(reply_markup=None)
        recipients = await dating_db.male_broadcast_recipient_ids()
        files: dict[int, str] = {}
        sent = blocked = unavailable = errors = 0
        for user_id in recipients:
            index = sent % len(COVERS) if pending[1] == "mix" else int(pending[1]) - 1
            photo = files.get(index) or FSInputFile(MEDIA_DIR / COVERS[index])
            try:
                delivered = await _send_photo(bot, user_id, photo)
                files[index] = delivered.photo[-1].file_id
                sent += 1
            except TelegramForbiddenError as exc:
                if "bot was blocked by the user" in str(exc).casefold():
                    try:
                        await dating_db.set_bot_blocked(user_id, True)
                    except sqlite3.Error:
                        logger.exception("Не удалось сохранить блокировку бота пользователем %s", user_id)
                    blocked += 1
                else:
                    unavailable += 1
                    logger.warning("Недоступный чат в VIP-рассылке для пользователя %s: %s", user_id, exc)
            except TelegramAPIError as exc:
                errors += 1
                logger.warning("Не доставлено VIP-сообщение пользователю %s: %s", user_id, exc)
            await asyncio.sleep(0.12)

        await message.answer(
            f"<b>Рассылка завершена</b>\n\nОтправлено: {sent}\n"
            f"Заблокировали бота: {blocked}\n"
            f"Другие недоступные чаты: {unavailable}\nОшибок отправки: {errors}",
            parse_mode="HTML",
        )


async def pick_recommendation(user_id: int, excluded: tuple[int, ...] = ()) -> dict | None:
    return await dating_db.random_real_female_profile(user_id, excluded)


async def reveal_recommendation(
    message: Message, state: FSMContext, bot: Bot, user_id: int, broadcast_message_id: int,
) -> None:
    if not await dating_db.claim_vipmail_reveal(user_id, broadcast_message_id):
        return

    excluded = []
    try:
        for _ in range(5):
            candidate = await pick_recommendation(user_id, tuple(excluded))
            if not candidate:
                break
            if not excluded:
                await state.clear()
            if await send_profile_card(
                bot, message.chat.id, candidate, state, viewer_id=user_id, viewer_premium=True,
            ):
                return
            excluded.append(candidate["user_id"])
    except (TelegramBadRequest, TelegramForbiddenError):
        await dating_db.release_vipmail_reveal(user_id, broadcast_message_id)
        raise

    await dating_db.release_vipmail_reveal(user_id, broadcast_message_id)
    await message.answer("Сейчас подходящей анкеты нет. Загляни позже.")


async def _answer_show(callback: CallbackQuery) -> None:
    try:
        await callback.answer()
    except TelegramBadRequest as exc:
        error = exc.message.casefold()
        if "query is too old" not in error and "query id is invalid" not in error:
            raise


@router.callback_query(F.data.in_({"vipmail:show", "vipmail:later"}))
async def open_recommendation(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    user_id, message = callback.from_user.id, callback.message
    if not isinstance(message, Message) or not _private_for(message, user_id):
        await callback.answer("Открой сообщение в личном чате с ботом.", show_alert=True)
        return
    if callback.data == "vipmail:later":
        await callback.answer("Можно вернуться к этому сообщению позже.")
        await message.edit_reply_markup(reply_markup=_recipient_keyboard(later=False))
        return

    _, (until, opened) = await asyncio.gather(
        _answer_show(callback), dating_db.vipmail_access(user_id, message.message_id),
    )
    if opened:
        return
    if until > int(time.time()):
        await reveal_recommendation(message, state, bot, user_id, message.message_id)
        return

    text = await build_premium_text(user_id, until=until)
    await send_html(
        bot, message.chat.id,
        "<b>⭐️ Открой анкету с Premium</b>\n"
        "После оплаты откроется анкета девушки, которой ты понравился.\n\n" + text,
        reply_markup=premium_kb(False, recommendation_message_id=message.message_id),
    )
