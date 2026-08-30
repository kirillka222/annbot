"""
handlers/moderation.py — проверка анкет админом.

Новая анкета не попадает в ленту, пока её не одобрят. Команда /moderation
показывает очередь по одной: сначала текст анкеты, затем сам кружок с
кнопками решения под ним — ровно так, как анкету увидят пользователи.

Решения:
  ✅ Одобрить  — анкета уходит в ленту, автору приходит уведомление;
  ❌ Отклонить — автору приходит причина, анкету нужно заполнить заново;
  🚫 Забанить  — для откровенно недопустимого содержимого.
"""

import html
import logging

from aiogram import Bot, F, Router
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
    "face": ("Не видно лица", "на кружке не видно лица"),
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


def decision_kb(user_id: int) -> InlineKeyboardMarkup:
    approve = InlineKeyboardButton(
        text="✅ Одобрить", callback_data=f"mod:ok:{user_id}"
    )
    approve.style = "success"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [approve, InlineKeyboardButton(
                text="❌ Отклонить", callback_data=f"mod:no:{user_id}"
            )],
            [
                InlineKeyboardButton(text="🚫 Бан", callback_data=f"mod:ban:{user_id}"),
                InlineKeyboardButton(text="⏭ Пропустить", callback_data="mod:next"),
            ],
        ]
    )


def reasons_kb(user_id: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=title, callback_data=f"mod:why:{code}:{user_id}")]
        for code, (title, _) in REJECT_REASONS.items()
    ]
    rows.append([InlineKeyboardButton(text="« Назад", callback_data=f"mod:card:{user_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ==========================================================================
# ОЧЕРЕДЬ
# ==========================================================================

async def send_next_pending(bot: Bot, chat_id: int, admin_id: int) -> None:
    """Показывает следующую анкету из очереди на модерацию."""
    queue = await dating_db.moderation_queue(limit=1)
    total = await dating_db.moderation_count()

    if not queue:
        await bot.send_message(
            chat_id,
            "✅ <b>Очередь пуста</b>\n\nВсе анкеты проверены.",
            parse_mode="HTML",
        )
        return

    profile = queue[0]

    await bot.send_message(
        chat_id, format_for_admin(profile, 1, total), parse_mode="HTML"
    )

    try:
        await bot.send_video_note(
            chat_id,
            profile["video_note_id"],
            reply_markup=decision_kb(profile["user_id"]),
        )
    except Exception as e:
        # Кружок мёртв — анкету пропускаем и снимаем с публикации
        logger.warning("Битый кружок в модерации у %s: %s", profile["user_id"], e)
        await dating_db.set_moderation(
            profile["user_id"], dating_db.MOD_REJECTED, "кружок не читается"
        )
        await dating_db.update_field(profile["user_id"], "video_note_id", None)
        await bot.send_message(
            chat_id, "⚠️ Кружок не открывается — анкета отклонена автоматически."
        )
        await send_next_pending(bot, chat_id, admin_id)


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
        f"🪪 Всего анкет с кружком: <b>{stats['profiles']}</b>\n\n"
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

    # Показать варианты причин отклонения
    if action == "no":
        user_id = int(parts[2])
        await callback.answer()
        try:
            await callback.message.edit_reply_markup(reply_markup=reasons_kb(user_id))
        except Exception:
            pass
        return

    # Вернуться от причин к решению
    if action == "card":
        user_id = int(parts[2])
        await callback.answer()
        try:
            await callback.message.edit_reply_markup(reply_markup=decision_kb(user_id))
        except Exception:
            pass
        return

    # Одобрение
    if action == "ok":
        user_id = int(parts[2])
        ok = await dating_db.set_moderation(user_id, dating_db.MOD_APPROVED)

        if not ok:
            await callback.answer("Анкету уже проверил другой админ", show_alert=True)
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
        code, user_id = parts[2], int(parts[3])
        admin_title, user_reason = REJECT_REASONS.get(code, REJECT_REASONS["other"])

        ok = await dating_db.set_moderation(
            user_id, dating_db.MOD_REJECTED, admin_title
        )
        if not ok:
            await callback.answer("Анкету уже проверил другой админ", show_alert=True)
            return

        await dating_db.set_active(user_id, False)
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
                "Запишите кружок при хорошем свете, чтобы было видно лицо.",
                parse_mode="HTML",
            )
        except Exception:
            pass

        await send_next_pending(bot, chat_id, callback.from_user.id)
        return

    # Бан
    if action == "ban":
        user_id = int(parts[2])
        await dating_db.set_moderation(user_id, dating_db.MOD_REJECTED, "бан")
        await dating_db.set_active(user_id, False)

        try:
            await db.set_banned(user_id, True)
        except Exception as e:
            logger.warning("Не удалось забанить %s: %s", user_id, e)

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
