"""
handlers/moderation.py — проверка анкет админом.

Новая анкета не попадает в ленту, пока её не одобрят. Команда /moderation
показывает очередь по одной: фото с подписью или кружок с описанием ниже.

Решения:
  ✅ Одобрить  — анкета уходит в ленту, автору приходит уведомление;
  ❌ Отклонить — автору приходит причина, анкету нужно заполнить заново;
  🚫 Забанить  — для откровенно недопустимого содержимого.
"""

import html
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

import dating_db
import db
from config import config

logger = logging.getLogger(__name__)
router = Router(name="moderation")


GENDER_EMOJI = {"male": "👨", "female": "👩"}
LOOKING_TEXT = {"male": "парней", "female": "девушек", "any": "всех"}

# Причины отклонения: код → (текст админу, текст автору анкеты)
REJECT_REASONS = {
    "face": ("Не видно лица", "на фото или кружке не видно лица"),
    "adult": ("Материал 18+", "недопустимое содержимое"),
    "ads": ("Реклама или спам", "реклама или спам"),
    "minor": ("Похоже на ребёнка", "анкета не прошла проверку возраста"),
    "other": ("Другое", "анкета не соответствует правилам"),
}


def esc(text) -> str:
    return html.escape(str(text)) if text else ""


def is_admin(user_id: int) -> bool:
    return user_id in config.admin_ids


def format_for_admin(profile: dict, position: int, total: int) -> str:
    """Карточка анкеты глазами админа — с ID и служебными данными."""
    emoji = GENDER_EMOJI.get(profile.get("gender") or "", "👤")
    looking = LOOKING_TEXT.get(profile.get("looking_for") or "any", "всех")
    username = profile.get("username")
    contact = f"@{username}" if username else "без username"

    text = (
        f"🔍 <b>Модерация {position}/{total}</b>\n\n"
        f"{emoji} <b>{esc(profile.get('name'))}</b>, {profile.get('age')}\n"
    )

    bio = profile.get("bio")
    if bio:
        text += f"\n{esc(bio)}\n"

    text += (
        f"\n🔎 Ищет: {looking}\n"
        f"🆔 <code>{profile['user_id']}</code> · {esc(contact)}"
    )
    return text


def decision_kb(user_id: int, revision: int) -> InlineKeyboardMarkup:
    approve = InlineKeyboardButton(
        text="✅ Одобрить", callback_data=f"mod:ok:{user_id}:{revision}"
    )
    approve.style = "success"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [approve, InlineKeyboardButton(
                text="❌ Отклонить", callback_data=f"mod:no:{user_id}:{revision}"
            )],
            [
                InlineKeyboardButton(text="🚫 Бан", callback_data=f"mod:ban:{user_id}:{revision}"),
                InlineKeyboardButton(text="⏭ Пропустить", callback_data="mod:next"),
            ],
        ]
    )


def reasons_kb(user_id: int, revision: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=title, callback_data=f"mod:why:{code}:{user_id}:{revision}")]
        for code, (title, _) in REJECT_REASONS.items()
    ]
    rows.append([InlineKeyboardButton(text="« Назад", callback_data=f"mod:card:{user_id}:{revision}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ==========================================================================
# ОЧЕРЕДЬ
# ==========================================================================

async def send_next_pending(bot: Bot, chat_id: int, admin_id: int) -> None:
    """Показывает следующую анкету из очереди на модерацию."""
    from handlers.dating import is_invalid_profile_media, send_anketa_card

    while queue := await dating_db.moderation_queue(limit=1):
        profile = queue[0]
        user_id = profile["user_id"]
        revision = profile["moderation_revision"]
        total = await dating_db.moderation_count()
        try:
            await send_anketa_card(
                bot, chat_id, profile, format_for_admin(profile, 1, total), decision_kb(user_id, revision),
            )
            return
        except TelegramBadRequest as exc:
            if not is_invalid_profile_media(exc):
                raise
            logger.warning("Вложение анкеты %s не открывается на модерации", user_id)
            if await dating_db.set_moderation(
                user_id, dating_db.MOD_REJECTED, "вложение анкеты не открывается", revision=revision,
            ):
                await bot.send_message(
                    chat_id, "⚠️ Вложение анкеты не открывается. Анкета отклонена.",
                )

    await bot.send_message(
        chat_id, "✅ <b>Очередь пуста</b>\n\nВсе анкеты проверены.", parse_mode="HTML",
    )


@router.message(Command("moderation"))
@router.message(Command("mod"))
async def cmd_moderation(message: Message, bot: Bot) -> None:
    """Открывает очередь анкет на проверку."""
    if not is_admin(message.from_user.id):
        return

    total = await dating_db.moderation_count()
    if not total:
        await message.answer(
            "✅ <b>Очередь пуста</b>\n\nНовых анкет на проверку нет.",
            parse_mode="HTML",
        )
        return

    await message.answer(
        f"🔍 <b>Анкет на модерации: {total}</b>\n\n"
        "Показываю по одной — так же, как их видят пользователи.",
        parse_mode="HTML",
    )
    await send_next_pending(bot, message.chat.id, message.from_user.id)


@router.message(Command("modstats"))
async def cmd_mod_stats(message: Message) -> None:
    """Сводка по модерации."""
    if not is_admin(message.from_user.id):
        return

    pending = await dating_db.moderation_count()
    stats = await dating_db.dating_stats()

    await message.answer(
        f"🔍 <b>Модерация</b>\n\n"
        f"⏳ Ждут проверки: <b>{pending}</b>\n"
        f"✅ Одобрено и активно: <b>{stats['active']}</b>\n"
        f"🪪 Всего анкет с фото, видео или кружком: <b>{stats['profiles']}</b>\n\n"
        f"Открыть очередь: /moderation",
        parse_mode="HTML",
    )


# ==========================================================================
# РЕШЕНИЯ
# ==========================================================================

@router.callback_query(F.data.startswith("mod:"))
async def cb_moderation(callback: CallbackQuery, bot: Bot) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer()
        return

    parts = callback.data.split(":")
    action = parts[1]
    chat_id = callback.message.chat.id

    # Пропустить — просто следующая анкета
    if action == "next":
        await callback.answer()
        await send_next_pending(bot, chat_id, callback.from_user.id)
        return

    if len(parts) != (5 if action == "why" else 4):
        await callback.answer("Открой /moderation, чтобы увидеть актуальную анкету.", show_alert=True)
        return

    user_id, revision = map(int, parts[-2:])

    # Показать варианты причин отклонения
    if action == "no":
        await callback.answer()
        try:
            await callback.message.edit_reply_markup(reply_markup=reasons_kb(user_id, revision))
        except Exception:
            pass
        return

    # Вернуться от причин к решению
    if action == "card":
        await callback.answer()
        try:
            await callback.message.edit_reply_markup(reply_markup=decision_kb(user_id, revision))
        except Exception:
            pass
        return

    # Одобрение
    if action == "ok":
        ok = await dating_db.set_moderation(user_id, dating_db.MOD_APPROVED, revision=revision)

        if not ok:
            await callback.answer("Анкета обновилась или уже проверена", show_alert=True)
            return

        await callback.answer("Одобрено")
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        await bot.send_message(chat_id, f"✅ Анкета <code>{user_id}</code> одобрена",
                               parse_mode="HTML")

        try:
            await bot.send_message(
                user_id,
                "✅ <b>Ваша анкета одобрена!</b>\n\n"
                "Теперь её видят другие пользователи. "
                "Загляните в «Смотреть анкеты» — вдруг кто-то уже ждёт.",
                parse_mode="HTML",
            )
        except Exception:
            pass

        await send_next_pending(bot, chat_id, callback.from_user.id)
        return

    # Отклонение с причиной
    if action == "why":
        code = parts[2]
        admin_title, user_reason = REJECT_REASONS.get(code, REJECT_REASONS["other"])

        ok = await dating_db.set_moderation(
            user_id, dating_db.MOD_REJECTED, admin_title, revision=revision
        )
        if not ok:
            await callback.answer("Анкета обновилась или уже проверена", show_alert=True)
            return

        await callback.answer("Отклонено")

        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        await bot.send_message(
            chat_id,
            f"❌ Анкета <code>{user_id}</code> отклонена: {esc(admin_title)}",
            parse_mode="HTML",
        )

        try:
            await bot.send_message(
                user_id,
                "❌ <b>Анкета не прошла модерацию</b>\n\n"
                f"Причина: {esc(user_reason)}.\n\n"
                "Заполните анкету заново — команда /anketa. "
                "Добавьте фото, видео или кружок, где хорошо видно лицо.",
                parse_mode="HTML",
            )
        except Exception:
            pass

        await send_next_pending(bot, chat_id, callback.from_user.id)
        return

    # Бан
    if action == "ban":
        if not await dating_db.set_moderation(
            user_id, dating_db.MOD_REJECTED, "бан", revision=revision, ban=True,
        ):
            await callback.answer("Анкета обновилась или уже проверена", show_alert=True)
            return

        await callback.answer("Забанен", show_alert=True)
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        await bot.send_message(
            chat_id, f"🚫 Пользователь <code>{user_id}</code> заблокирован",
            parse_mode="HTML",
        )

        await send_next_pending(bot, chat_id, callback.from_user.id)
        return

    await callback.answer()
