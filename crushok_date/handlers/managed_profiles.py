"""Управление анкетами бота из приватного чата администратора."""

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import dating_db
from config import config
from handlers.dating import (
    esc, format_profile, is_invalid_profile_media, notify_match,
    send_anketa_card, start_anketa_wizard,
)
from keyboards import MAIN_MENU
from states import ManagedBrowseStates, ManagedDeleteStates

router = Router(name="managed_profiles")
PAGE_SIZE = 8


def _allowed(user_id: int, message: Message) -> bool:
    return user_id in config.admin_ids and message.chat.type == "private"


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=f"managed:{data}")


async def _profile(user_id: int) -> dict | None:
    profile = await dating_db.get_profile(user_id)
    if profile and profile["managed_by"] is not None and profile["anketa_done"]:
        return profile
    return None


async def show_managed_profiles(message: Message, page: int = 0) -> None:
    profiles = await dating_db.list_managed_profiles(PAGE_SIZE + 1, page * PAGE_SIZE)
    rows = []
    for profile in profiles[:PAGE_SIZE]:
        status = "🚫" if profile["banned"] else "🎭" if profile["is_active"] else "🙈"
        rows.append([_button(f"{status} {profile['name']}, {profile['age']}", f"view:{profile['user_id']}")])

    nav = []
    if page > 0:
        nav.append(_button("⬅️ Назад", f"list:{page - 1}"))
    if len(profiles) > PAGE_SIZE:
        nav.append(_button("Далее ➡️", f"list:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([_button("➕ Создать анкету", "new")])

    title = "🎭 <b>Анкеты бота</b>"
    if not profiles:
        title += "\n\nНа этой странице нет анкет."
    await message.answer(title, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
                         parse_mode="HTML")


async def show_managed_profile(bot: Bot, chat_id: int, user_id: int, *, notice: str = "") -> None:
    profile = await _profile(user_id)
    if not profile:
        await bot.send_message(
            chat_id, "Анкета уже недоступна.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_button("« К списку", "list:0")]]),
        )
        return

    rows = []
    if profile["is_active"] and not profile["banned"]:
        pending = await dating_db.pending_likes_count(user_id)
        rows.append([
            _button(f"💌 Входящие ({pending})", f"incoming:{user_id}"),
            _button("🪪 Оценить анкеты", f"feed:{user_id}"),
        ])
    edit_row = [_button("✏️ Изменить", f"edit:{user_id}")]
    if not profile["banned"]:
        edit_row.append(
            _button("🙈 Скрыть", f"hide:{user_id}") if profile["is_active"]
            else _button("👀 Показать", f"show:{user_id}")
        )
    rows += [
        edit_row,
        [_button("🗑 Удалить", f"delete:{user_id}"), _button("« К списку", "list:0")],
    ]

    status = "заблокирована" if profile["banned"] else "в ленте" if profile["is_active"] else "скрыта"
    title = f"<b>Управление анкетой</b> · {status}"
    caption = format_profile(profile, header=title)
    if notice:
        caption = f"{caption}\n\n{notice}"
    keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
    try:
        await send_anketa_card(bot, chat_id, profile, caption, keyboard)
    except TelegramBadRequest as exc:
        if not is_invalid_profile_media(exc):
            raise
        await bot.send_message(chat_id, f"{caption}\n\n⚠️ Вложение недоступно.",
                               reply_markup=keyboard, parse_mode="HTML")


async def _show_queue(
    bot: Bot, message: Message, state: FSMContext, actor: dict, mode: str
) -> None:
    actor_id = actor["user_id"]
    await state.clear()
    back = _button("« К анкете", f"view:{actor_id}")
    incoming = mode == "incoming"
    if not actor["is_active"] or actor["banned"]:
        await message.answer(
            "Чтобы оценивать анкеты, сначала включи эту анкету.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[back]]),
        )
        return

    excluded = []
    for _ in range(5):
        if incoming:
            candidate = await dating_db.get_pending_like(actor_id, tuple(excluded), real_only=True)
        else:
            candidate = await dating_db.next_candidate(actor_id, tuple(excluded), real_only=True)
        if not candidate:
            break

        target_id = candidate["user_id"]
        section = "Входящий лайк" if incoming else "Новая анкета"
        header = f"<b>{section}</b>\n🎭 Оцениваешь как <b>{esc(actor['name'])}</b>"
        if incoming and candidate.get("message"):
            header += f"\n\n💬 {esc(candidate['message'])}"
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [_button("❤️ Лайк", "like"), _button("👎 Пропустить", "skip")],
            [back],
        ])
        try:
            card = await send_anketa_card(
                bot, message.chat.id, candidate, format_profile(candidate, header=header), keyboard,
            )
        except TelegramBadRequest as exc:
            if not is_invalid_profile_media(exc):
                raise
            excluded.append(target_id)
            continue

        await state.set_state(ManagedBrowseStates.viewing)
        await state.update_data(actor_id=actor_id, target_id=target_id, mode=mode, message_id=card.message_id)
        return

    text = "Новых входящих лайков нет." if incoming else "Новых анкет для оценки нет."
    await message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[back]]))


@router.message(Command("createfake", "fakes"))
async def managed_profile_command(message: Message, state: FSMContext, command: CommandObject) -> None:
    if not _allowed(message.from_user.id, message):
        await message.answer("Команда доступна администраторам в личном чате с ботом.")
        return
    await state.clear()
    if command.command.lower() == "createfake":
        await start_anketa_wizard(message, state, managed=True)
    else:
        await show_managed_profiles(message)


@router.callback_query(F.data.regexp(
    r"^managed:(?:new|list:[0-9]{1,6}|(?:view|edit|hide|show|feed|incoming|delete):-[0-9]{1,18})$"
))
async def managed_profile_action(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    message = callback.message
    if not isinstance(message, Message) or not _allowed(callback.from_user.id, message):
        await callback.answer("Нет доступа.", show_alert=True)
        return

    await callback.answer()
    await state.clear()
    _, action, *argument = callback.data.split(":")
    if action == "new":
        await start_anketa_wizard(message, state, user=callback.from_user, managed=True)
        return
    if action == "list":
        await show_managed_profiles(message, int(argument[0]))
        return

    user_id = int(argument[0])
    profile = await _profile(user_id)
    if profile and action == "delete":
        confirmation = await message.answer(
            f"Удалить анкету <b>{esc(profile['name'])}</b> вместе с её лайками и симпатиями?",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                _button("Удалить навсегда", "confirm_delete"),
                _button("Отмена", f"view:{user_id}"),
            ]]),
            parse_mode="HTML",
        )
        await state.set_state(ManagedDeleteStates.confirming)
        await state.update_data(
            managed_id=user_id, revision=profile["moderation_revision"], message_id=confirmation.message_id,
        )
        return
    if profile and action == "edit":
        await start_anketa_wizard(
            message, state, user=callback.from_user, managed=True, managed_id=user_id,
        )
        return
    if profile and action in {"feed", "incoming"}:
        await _show_queue(bot, message, state, profile, action)
        return
    if profile and action in {"hide", "show"}:
        await dating_db.set_managed_profile_active(user_id, action == "show")
    await show_managed_profile(bot, message.chat.id, user_id)


@router.callback_query(F.data == "managed:confirm_delete")
async def managed_profile_delete(callback: CallbackQuery, state: FSMContext) -> None:
    message = callback.message
    if not isinstance(message, Message) or not _allowed(callback.from_user.id, message):
        await callback.answer("Нет доступа.", show_alert=True)
        return

    data = await state.get_data()
    if (await state.get_state() != ManagedDeleteStates.confirming.state
            or data.get("message_id") != message.message_id):
        await callback.answer("Подтверждение устарело. Открой анкету заново.", show_alert=True)
        return

    deleted = await dating_db.delete_managed_profile(data["managed_id"], data["revision"])
    await state.clear()
    status = "Анкета удалена." if deleted else "Анкета изменилась или уже удалена."
    await callback.answer(status, show_alert=not deleted)
    try:
        await message.edit_text(status)
    except TelegramBadRequest:
        pass
    await show_managed_profiles(message)


@router.callback_query(F.data.in_({"managed:like", "managed:skip"}))
async def managed_profile_rate(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    message = callback.message
    if not isinstance(message, Message) or not _allowed(callback.from_user.id, message):
        await callback.answer("Нет доступа.", show_alert=True)
        return

    data = await state.get_data()
    if (await state.get_state() != ManagedBrowseStates.viewing.state
            or data.get("message_id") != message.message_id):
        await callback.answer("Карточка уже закрыта. Открой анкету в /fakes.", show_alert=True)
        return

    actor_id, target_id, mode = data["actor_id"], data["target_id"], data["mode"]
    result = await dating_db.rate_from_managed_profile(
        actor_id, target_id, like=callback.data == "managed:like", incoming=mode == "incoming",
    )
    await state.clear()
    await callback.answer(
        "Анкета уже недоступна для оценки." if result is None
        else "Взаимная симпатия!" if result else "Оценка сохранена.",
        show_alert=result is None,
    )
    if result:
        await notify_match(bot, actor_id, target_id)

    try:
        await message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass
    actor = await _profile(actor_id)
    if actor:
        await _show_queue(bot, message, state, actor, mode)
    else:
        await show_managed_profiles(message)
