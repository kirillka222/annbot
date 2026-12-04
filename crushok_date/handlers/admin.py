import html
import logging
import os
import time
from datetime import datetime
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, LinkPreviewOptions

import aiosqlite
import dating_db
import maintenance
import db
import economy
from config import config

logger = logging.getLogger(__name__)
router = Router(name="admin")


class SeedStates(StatesGroup):
    waiting_video = State()
    waiting_user_id = State()


def _is_admin(user_id: int) -> bool:
    return user_id in config.admin_ids


async def safe_answer(
    callback: CallbackQuery, text: str = "", show_alert: bool = False
) -> None:
    """callback.answer(), не падающий на устаревшем callback query."""
    try:
        await callback.answer(text, show_alert=show_alert)
    except Exception as e:
        logger.debug("Не удалось ответить на callback: %s", e)


# ========== ВСПОМОГАТЕЛЬНАЯ ФУНКЦИЯ ==========

async def _get_or_create_user_with_username(bot: Bot, user_id: int) -> dict:
    """Получить или создать пользователя с получением username через Telegram API."""
    user = await db.get_user(user_id)
    if user:
        return user

    # Пытаемся получить username через Telegram API
    username = None
    try:
        chat = await bot.get_chat(user_id)
        username = chat.username
        logger.info(f"Получен username {username} для пользователя {user_id} через Telegram API")
    except Exception as e:
        logger.warning(f"Не удалось получить username для {user_id}: {e}")

    # Создаём пользователя
    await db.get_or_create_user(user_id, username, None)
    user = await db.get_user(user_id)
    return user


# ========== КОМАНДЫ ДЛЯ УПРАВЛЕНИЯ ПОДПИСКОЙ ==========

@router.message(Command("subon"))
async def cmd_subscription_on(message: Message) -> None:
    """Включить обязательную подписку."""
    if not _is_admin(message.from_user.id):
        return

    config.force_subscription = True
    import os
    with open(".env", "r") as f:
        lines = f.readlines()

    found = False
    for i, line in enumerate(lines):
        if line.startswith("FORCE_SUBSCRIPTION="):
            lines[i] = "FORCE_SUBSCRIPTION=True\n"
            found = True
            break

    if not found:
        lines.append("FORCE_SUBSCRIPTION=True\n")

    with open(".env", "w") as f:
        f.writelines(lines)

    await message.answer(
        "✅ Обязательная подписка ВКЛЮЧЕНА!\n\n"
        "Теперь пользователи должны подписаться на каналы перед просмотром кружков."
    )


@router.message(Command("suboff"))
async def cmd_subscription_off(message: Message) -> None:
    """Отключить обязательную подписку."""
    if not _is_admin(message.from_user.id):
        return

    config.force_subscription = False
    import os
    with open(".env", "r") as f:
        lines = f.readlines()

    found = False
    for i, line in enumerate(lines):
        if line.startswith("FORCE_SUBSCRIPTION="):
            lines[i] = "FORCE_SUBSCRIPTION=False\n"
            found = True
            break

    if not found:
        lines.append("FORCE_SUBSCRIPTION=False\n")

    with open(".env", "w") as f:
        f.writelines(lines)

    await message.answer(
        "❌ Обязательная подписка ОТКЛЮЧЕНА!\n\n"
        "Теперь пользователи могут просматривать кружки без подписки на каналы."
    )


@router.message(Command("substatus"))
async def cmd_subscription_status(message: Message) -> None:
    """Показать статус обязательной подписки."""
    if not _is_admin(message.from_user.id):
        return

    status = "ВКЛЮЧЕНА" if config.force_subscription else "ОТКЛЮЧЕНА"
    channels_count = len(config.channels)

    text = "📊 Статус обязательной подписки:\n\n"
    text += "Состояние: " + status + "\n"
    text += "Количество каналов: " + str(channels_count) + "\n\n"

    if config.channels:
        text += "📢 Каналы:\n"
        for i, channel in enumerate(config.channels, 1):
            text += str(i) + ". " + channel['name'] + " - " + channel['url'] + "\n"
    else:
        text += "⚠️ Каналы не настроены!\n"

    text += "\n🛠 Команды:\n"
    text += "/subon - включить подписку\n"
    text += "/suboff - отключить подписку\n"
    text += "/substatus - показать статус"

    await message.answer(text)


# ========== АДМИН-ПАНЕЛЬ ==========

ADMIN_PANEL_TEXT = (
    "👑 <b>Панель администратора</b>\n\n"
    "Команды по пользователям:\n"
    "<code>/user id</code> или <code>/user @username</code> — карточка со статистикой\n"
    "<code>/deluser id</code> или <code>/deluser @username</code> — удалить\n"
    "<code>/circles</code> — все кружки · <code>/photos</code> — анкеты с фото\n"
    "<code>/videos</code> — анкеты с видео · <code>/pinboard</code> — закрепления для /start\n"
    "<code>/stats</code> — общая статистика\n\n"
    "<code>/vipmail</code> — предпросмотр и отправка рассылки Premium\n"
    "<code>/createfake</code> — создать анкету бота · <code>/fakes</code> — управление\n\n"
    "Выберите действие:"
)


def _admin_panel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📊 Статистика", callback_data="admin_stats")],
            [InlineKeyboardButton(text="📹 Все кружки", callback_data="acp:0")],
            [
                InlineKeyboardButton(text="📷 Анкеты с фото", callback_data="app:0"),
                InlineKeyboardButton(text="🎬 Анкеты с видео", callback_data="avp:0"),
            ],
            [InlineKeyboardButton(text="📌 Закреплённые", callback_data="acpinned")],
            [InlineKeyboardButton(text="🎭 Анкеты бота", callback_data="managed:list:0")],
            [InlineKeyboardButton(text="🗑 Удалить все кружки", callback_data="admin_delete_all_circles")],
            [InlineKeyboardButton(text="👥 Список пользователей", callback_data="admin_users_list")],
            [InlineKeyboardButton(text="🔄 Очистить все анкеты", callback_data="admin_clear_ankets")],
            [InlineKeyboardButton(text="❌ Закрыть", callback_data="admin_close")],
        ]
    )


@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    """Панель администратора."""
    if not _is_admin(message.from_user.id):
        await message.answer("⛔ У вас нет доступа к этой команде.")
        return

    await message.answer(
        ADMIN_PANEL_TEXT,
        reply_markup=_admin_panel_kb(),
        parse_mode="HTML"
    )


# ========== СТАТИСТИКА ==========

@router.callback_query(F.data == "admin_stats")
async def admin_stats(callback: CallbackQuery) -> None:
    """Показывает статистику бота."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    await safe_answer(callback)

    total_users = await db.get_total_users()
    total_circles = await db.get_total_kruzhki()
    total_views = await db.get_total_views()
    with_anketa = await db.get_with_anketa_count()

    text = (
        f"📊 <b>Статистика бота</b>\n\n"
        f"👥 Всего пользователей: <b>{total_users}</b>\n"
        f"📹 Всего кружков: <b>{total_circles}</b>\n"
        f"👀 Всего просмотров: <b>{total_views}</b>\n"
        f"📝 С анкетой: <b>{with_anketa}</b>\n"
    )

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📹 Кружки", callback_data="acp:0")],
            [
                InlineKeyboardButton(text="📷 Анкеты с фото", callback_data="app:0"),
                InlineKeyboardButton(text="🎬 Анкеты с видео", callback_data="avp:0"),
            ],
            [InlineKeyboardButton(text="🚀 Запустили за 24 часа", callback_data="starts24:0")],
            [InlineKeyboardButton(text="🔗 Реферальные ссылки в био", callback_data="rbio:0")],
            [InlineKeyboardButton(text="« Назад", callback_data="admin_back")]
        ]
    )

    try:
        await callback.message.edit_text(
            text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )
    except Exception:
        await callback.message.delete()
        await callback.message.answer(
            text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )


# ========== УДАЛЕНИЕ ВСЕХ КРУЖКОВ ==========

@router.callback_query(F.data == "admin_delete_all_circles")
async def admin_delete_all_circles_confirm(callback: CallbackQuery) -> None:
    """Подтверждение удаления всех кружков."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    await safe_answer(callback)

    total = await db.get_total_kruzhki()

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text=f"⚠️ ДА, УДАЛИТЬ ВСЕ {total} КРУЖКОВ",
                callback_data="admin_delete_all_circles_confirm"
            )],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_back")]
        ]
    )

    text = (
        f"⚠️ <b>ВНИМАНИЕ!</b>\n\n"
        f"Вы собираетесь удалить <b>ВСЕ КРУЖКИ</b> пользователей.\n"
        f"Всего кружков: <b>{total}</b>\n\n"
        f"<b>Это действие нельзя отменить!</b>\n\n"
        f"Для подтверждения нажмите кнопку ниже."
    )

    try:
        await callback.message.edit_text(
            text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )
    except Exception:
        await callback.message.delete()
        await callback.message.answer(
            text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )


@router.callback_query(F.data == "admin_delete_all_circles_confirm")
async def admin_delete_all_circles_execute(callback: CallbackQuery, bot: Bot) -> None:
    """Выполняет удаление всех кружков."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    await safe_answer(callback, "⏳ Удаление кружков...")

    try:
        deleted = await db.delete_all_kruzhki()

        text = (
            f"✅ <b>Все кружки удалены!</b>\n\n"
            f"Удалено кружков: <b>{deleted}</b>\n"
        )

        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="« Назад в админку", callback_data="admin_back")]
            ]
        )

        try:
            await callback.message.edit_text(
                text,
                reply_markup=keyboard,
                parse_mode="HTML"
            )
        except Exception:
            await callback.message.delete()
            await callback.message.answer(
                text,
                reply_markup=keyboard,
                parse_mode="HTML"
            )

        logger.info(f"Админ {callback.from_user.id} удалил все {deleted} кружков")

    except Exception as e:
        logger.error(f"Ошибка при удалении всех кружков: {e}")
        await callback.message.answer(
            f"❌ Ошибка при удалении кружков: {e}"
        )


# ========== ОЧИСТКА АНКЕТ ==========

@router.callback_query(F.data == "admin_clear_ankets")
async def admin_clear_ankets_confirm(callback: CallbackQuery) -> None:
    """Подтверждение очистки всех анкет."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    await safe_answer(callback)

    with_anketa = await db.get_with_anketa_count()

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text=f"⚠️ ДА, УДАЛИТЬ ВСЕ {with_anketa} АНКЕТ",
                callback_data="admin_clear_ankets_confirm"
            )],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_back")]
        ]
    )

    text = (
        f"⚠️ <b>ВНИМАНИЕ!</b>\n\n"
        f"Вы собираетесь удалить <b>ВСЕ АНКЕТЫ</b> пользователей.\n"
        f"Всего анкет: <b>{with_anketa}</b>\n\n"
        f"<b>Это действие нельзя отменить!</b>\n\n"
        f"Для подтверждения нажмите кнопку ниже."
    )

    try:
        await callback.message.edit_text(
            text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )
    except Exception:
        await callback.message.delete()
        await callback.message.answer(
            text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )


@router.callback_query(F.data == "admin_clear_ankets_confirm")
async def admin_clear_ankets_execute(callback: CallbackQuery) -> None:
    """Выполняет удаление всех анкет."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    await safe_answer(callback, "⏳ Удаление анкет...")

    try:
        deleted = await db.clear_all_ankets()

        text = (
            f"✅ <b>Все анкеты удалены!</b>\n\n"
            f"Удалено анкет: <b>{deleted}</b>\n"
        )

        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="« Назад в админку", callback_data="admin_back")]
            ]
        )

        try:
            await callback.message.edit_text(
                text,
                reply_markup=keyboard,
                parse_mode="HTML"
            )
        except Exception:
            await callback.message.delete()
            await callback.message.answer(
                text,
                reply_markup=keyboard,
                parse_mode="HTML"
            )

        logger.info(f"Админ {callback.from_user.id} удалил все {deleted} анкет")

    except Exception as e:
        logger.error(f"Ошибка при удалении анкет: {e}")
        await callback.message.answer(
            f"❌ Ошибка при удалении анкет: {e}"
        )


# ========== СПИСОК ПОЛЬЗОВАТЕЛЕЙ ==========

@router.callback_query(F.data == "admin_users_list")
async def admin_users_list(callback: CallbackQuery) -> None:
    """Показывает список пользователей (первые 10)."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    await safe_answer(callback)

    users = await db.get_users_list(limit=10)

    if not users:
        text = "👥 Пользователей пока нет."
    else:
        text = "👥 <b>Последние пользователи:</b>\n\n"
        for i, user in enumerate(users, 1):
            name = user.get('name') or user.get('username') or f"id{user['user_id']}"
            text += f"{i}. {name} (ID: <code>{user['user_id']}</code>)\n"

        text += (
            "\n🗑 Удалить пользователя: кнопка ниже или команда\n"
            "<code>/deluser id</code> · <code>/deluser @username</code>"
        )

    rows = []
    for user in users:
        if user["user_id"] in config.admin_ids:
            continue
        name = user.get('name') or user.get('username') or f"id{user['user_id']}"
        rows.append([InlineKeyboardButton(
            text=f"🗑 {name}"[:40],
            callback_data=f"deluser_ask:{user['user_id']}",
        )])

    rows.append([InlineKeyboardButton(text="« Назад", callback_data="admin_back")])
    keyboard = InlineKeyboardMarkup(inline_keyboard=rows)

    try:
        await callback.message.edit_text(
            text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )
    except Exception:
        await callback.message.delete()
        await callback.message.answer(
            text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )


# ========== НАВИГАЦИЯ ==========

@router.callback_query(F.data == "admin_back")
async def admin_back(callback: CallbackQuery) -> None:
    """Возврат в панель администратора.

    Раньше здесь вызывался cmd_admin(callback.message), а у callback.message
    from_user - это САМ БОТ, поэтому проверка прав не проходила и админ видел
    "⛔ У вас нет доступа". Теперь панель перерисовывается напрямую.
    """
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    await safe_answer(callback)

    try:
        await callback.message.edit_text(
            ADMIN_PANEL_TEXT,
            reply_markup=_admin_panel_kb(),
            parse_mode="HTML",
        )
    except Exception:
        await callback.message.answer(
            ADMIN_PANEL_TEXT,
            reply_markup=_admin_panel_kb(),
            parse_mode="HTML",
        )


@router.callback_query(F.data == "admin_close")
async def admin_close(callback: CallbackQuery) -> None:
    """Закрывает панель администратора."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    await safe_answer(callback)
    try:
        await callback.message.delete()
    except Exception:
        pass


# ========== ОСТАЛЬНЫЕ КОМАНДЫ ==========

@router.message(Command("stats"))
async def cmd_stats(message: Message) -> None:
    """Расширенная статистика бота."""
    if not _is_admin(message.from_user.id):
        return

    text = await _build_stats_text()
    await message.answer(text, reply_markup=_stats_kb(), parse_mode="HTML")


@router.callback_query(F.data == "stats_refresh")
async def cb_stats_refresh(callback: CallbackQuery) -> None:
    """Обновление расширенной статистики."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    await safe_answer(callback, "Обновляю...")
    text = await _build_stats_text()
    try:
        await callback.message.edit_text(
            text, reply_markup=_stats_kb(), parse_mode="HTML"
        )
    except Exception:
        # Текст не изменился или сообщение слишком старое - молча игнорируем
        pass


@router.message(Command("addcoins"))
async def cmd_addcoins(message: Message) -> None:
    if not _is_admin(message.from_user.id):
        return
    parts = message.text.split()
    if len(parts) != 3 or not parts[1].isdigit() or not parts[2].lstrip("-").isdigit():
        await message.answer("Использование: /addcoins user_id amount")
        return
    target_id, amount = int(parts[1]), int(parts[2])
    await db.add_coins(target_id, amount)
    await message.answer("✅ Начислено " + str(amount) + " монет пользователю " + str(target_id))


@router.message(Command("setcoins"))
async def cmd_setcoins(message: Message) -> None:
    """Установить точное количество монет: /setcoins <user_id> <amount>"""
    if not _is_admin(message.from_user.id):
        return
    parts = message.text.split()
    if len(parts) != 3 or not parts[1].isdigit() or not parts[2].lstrip("-").isdigit():
        await message.answer("Использование: /setcoins user_id amount")
        return
    target_id, amount = int(parts[1]), int(parts[2])

    async with aiosqlite.connect(config.db_path) as db_conn:
        await db_conn.execute(
            "UPDATE users SET coins = ? WHERE user_id = ?", (amount, target_id)
        )
        await db_conn.commit()

    await message.answer("✅ Баланс пользователя " + str(target_id) + " установлен на " + str(amount) + " монет")


@router.message(Command("ban"))
async def cmd_ban(message: Message, bot: Bot) -> None:
    """/ban <user_id> [причина] — заблокировать пользователя.

    Причина попадает в сообщение самому пользователю: без неё человек
    не понимает, за что забанен, и идёт в поддержку выяснять.
    """
    if not _is_admin(message.from_user.id):
        return

    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer(
            "<b>Заблокировать пользователя</b>\n\n"
            "<code>/ban &lt;user_id&gt; [причина]</code>\n\n"
            "Например:\n"
            "<code>/ban 8084003304 кружок без лица</code>",
            parse_mode="HTML",
        )
        return

    user_id = int(parts[1])
    reason = parts[2].strip() if len(parts) > 2 else None

    await db.set_banned(user_id, True)
    await dating_db.set_ban_reason(user_id, reason)
    await dating_db.set_active(user_id, False)

    await message.answer(
        f"🔨 Пользователь <code>{user_id}</code> забанен."
        + (f"\nПричина: {html.escape(reason)}" if reason else "\nБез причины."),
        parse_mode="HTML",
    )

    from handlers.premium import ban_notice_kb, ban_notice_text

    try:
        await bot.send_message(
            user_id,
            ban_notice_text(reason),
            reply_markup=ban_notice_kb(),
            parse_mode="HTML",
        )
    except Exception as e:
        logger.info("Не удалось уведомить %s о блокировке: %s", user_id, e)
        await message.answer("⚠️ Уведомление не доставлено — бот заблокирован.")


@router.message(Command("unban"))
async def cmd_unban(message: Message, bot: Bot) -> None:
    """/unban <user_id> — снять блокировку и сообщить об этом человеку."""
    if not _is_admin(message.from_user.id):
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Использование: /unban user_id")
        return

    user_id = int(parts[1])
    await db.set_banned(user_id, False)
    await dating_db.set_ban_reason(user_id, None)

    # Бан прячет анкету из ленты — разбан должен её вернуть, иначе человек
    # снова в боте, но его никто не видит, и он не понимает почему
    await dating_db.set_active(user_id, True)

    await message.answer(f"✅ Пользователь <code>{user_id}</code> разбанен.",
                         parse_mode="HTML")

    # Человеку важно узнать, что доступ вернули: иначе он просто не зайдёт,
    # решив, что бан всё ещё висит
    try:
        await bot.send_message(
            user_id,
            "✅ <b>Профиль успешно разблокирован!</b>\n\n"
            "Можете продолжать пользоваться ботом.",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.info("Не удалось уведомить %s о разблокировке: %s", user_id, e)
        await message.answer("⚠️ Уведомление не доставлено — бот заблокирован.")


@router.message(Command("pin"))
async def cmd_pin(message: Message) -> None:
    """Закрепить кружки пользователя, чтобы показывались первыми: /pin <user_id> [приоритет]"""
    if not _is_admin(message.from_user.id):
        return
    parts = message.text.split()
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await message.answer("Использование: /pin user_id [приоритет, по умолчанию 10]")
        return
    target_id = int(parts[1])
    priority = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 10
    await db.set_priority(target_id, priority)
    await message.answer(
        "📌 Кружки пользователя " + str(target_id) + " теперь показываются первыми (приоритет " + str(priority) + ").")


@router.message(Command("unpin"))
async def cmd_unpin(message: Message) -> None:
    if not _is_admin(message.from_user.id):
        return
    parts = message.text.split()
    if len(parts) != 2 or not parts[1].lstrip("-").isdigit():
        await message.answer("Использование: /unpin user_id")
        return
    await db.set_priority(int(parts[1]), 0)
    await message.answer("📌 Приоритет пользователя " + parts[1] + " сброшен.")


# ========== SEED — ДОБАВЛЕНИЕ КРУЖКА ОТ ЛЮБОГО ID ==========

@router.message(Command("seed"))
async def cmd_seed(message: Message, state: FSMContext, bot: Bot) -> None:
    """Загрузить кружок от имени конкретного пользователя."""
    if not _is_admin(message.from_user.id):
        return

    parts = message.text.split()

    if len(parts) == 2 and parts[1].isdigit():
        user_id = int(parts[1])
        # Получаем или создаём пользователя с username через Telegram API
        user = await _get_or_create_user_with_username(bot, user_id)

        await state.update_data(target_user_id=user_id)
        await state.set_state(SeedStates.waiting_video)
        await message.answer(
            f"📹 Пришли кружок (видео-заметку) для пользователя с ID {user_id}.\n"
            "Кружок появится в ленте как от этого пользователя."
        )
        return

    await state.set_state(SeedStates.waiting_video)
    await message.answer(
        "📹 Пришли кружок (видео-заметку) - он будет добавлен от тестового профиля.\n\n"
        "Или используй /seed user_id чтобы добавить от конкретного пользователя."
    )


@router.message(SeedStates.waiting_video, F.video_note)
async def process_seed_video(message: Message, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()
    target_user_id = data.get('target_user_id')

    if target_user_id:
        # Получаем или создаём пользователя с username через Telegram API
        user = await _get_or_create_user_with_username(bot, target_user_id)

        await db.add_kruzhok(target_user_id, message.video_note.file_id)
        username = user.get('username') or user.get('name') or "id" + str(target_user_id)
        await state.clear()
        await message.answer(
            f"✅ Кружок добавлен в ленту от пользователя {username} (ID: {target_user_id})!"
        )
    else:
        fake_id = await db.create_seed_profile(message.video_note.file_id, "Тестовый автор")
        await state.clear()
        await message.answer(
            f"✅ Тестовый кружок добавлен в ленту (id профиля {fake_id}).\n"
            "Чтобы указать конкретного пользователя, используй: /seed user_id"
        )


@router.message(SeedStates.waiting_video)
async def process_seed_wrong_type(message: Message, state: FSMContext, bot: Bot) -> None:
    if message.text and message.text.isdigit():
        user_id = int(message.text)
        # Получаем или создаём пользователя с username через Telegram API
        user = await _get_or_create_user_with_username(bot, user_id)

        await state.update_data(target_user_id=user_id)
        await message.answer(
            f"ID пользователя {user_id} сохранен. Теперь пришли кружок (видео-заметку)."
        )
        return

    await message.answer(
        "❌ Нужен именно кружок (видео-заметка).\n\n"
        "Или введи ID пользователя цифрами, чтобы добавить кружок от него."
    )


@router.message(Command("maskstyle"))
async def cmd_mask_style(message: Message) -> None:
    """Изменить стиль маскировки имен."""
    if not _is_admin(message.from_user.id):
        return

    parts = message.text.split()

    if len(parts) == 2 and parts[1].isdigit():
        style = int(parts[1])
        config.mask_style = style
        await message.answer(
            "✅ Стиль маскировки изменен на " + str(style) + "!\n\n"
                                                            "0 - Полное имя\n"
                                                            "1 - Только первая буква + звездочки\n"
                                                            "2 - Первая + последняя буква\n"
                                                            "3+ - Первая буква + N звездочек + последняя"
        )
        return

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="0 - Полное", callback_data="mask_0"),
                InlineKeyboardButton(text="1 - Только первая", callback_data="mask_1"),
            ],
            [
                InlineKeyboardButton(text="2 - Первая+последняя", callback_data="mask_2"),
                InlineKeyboardButton(text="3 - 3 звездочки", callback_data="mask_3"),
            ],
            [
                InlineKeyboardButton(text="5 - 5 звездочек", callback_data="mask_5"),
                InlineKeyboardButton(text="10 - 10 звездочек", callback_data="mask_10"),
            ],
        ]
    )

    current_style = config.mask_style
    await message.answer(
        "Текущий стиль маскировки: " + str(current_style) + "\n\nВыбери стиль:",
        reply_markup=keyboard
    )


@router.callback_query(F.data.startswith("mask_"))
async def cb_mask_style(callback: CallbackQuery) -> None:
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "Только для админов!", show_alert=True)
        return

    style = int(callback.data.split("_")[1])
    config.mask_style = style
    await safe_answer(callback, "Стиль изменен на " + str(style) + "!")
    await callback.message.edit_text(
        "✅ Стиль маскировки изменен на " + str(style) + "!\n\n"
                                                        "0 - Полное имя\n"
                                                        "1 - Только первая буква + звездочки\n"
                                                        "2 - Первая + последняя буква\n"
                                                        "3+ - Первая буква + N звездочек + последняя"
    )


# ========== БЫСТРАЯ КОМАНДА УДАЛЕНИЯ ВСЕХ КРУЖКОВ ==========

@router.message(Command("delete_all_circles"))
async def cmd_delete_all_circles(message: Message) -> None:
    """Быстрая команда для удаления всех кружков."""
    if not _is_admin(message.from_user.id):
        await message.answer("⛔ У вас нет доступа к этой команде.")
        return

    total = await db.get_total_kruzhki()

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text=f"⚠️ ДА, УДАЛИТЬ ВСЕ {total} КРУЖКОВ",
                callback_data="admin_delete_all_circles_confirm"
            )],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_back")]
        ]
    )

    text = (
        f"⚠️ <b>ВНИМАНИЕ!</b>\n\n"
        f"Вы собираетесь удалить <b>ВСЕ КРУЖКИ</b> пользователей.\n"
        f"Всего кружков: <b>{total}</b>\n\n"
        f"<b>Это действие нельзя отменить!</b>\n\n"
        f"Для подтверждения нажмите кнопку ниже."
    )

    await message.answer(
        text,
        reply_markup=keyboard,
        parse_mode="HTML"
    )

# ==========================================================================
# РАСШИРЕННАЯ СТАТИСТИКА (/stats)
# ==========================================================================

def _stats_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚀 Кто запустил бота за 24 часа", callback_data="starts24:0")],
            [InlineKeyboardButton(text="📹 Кружки", callback_data="acp:0")],
            [
                InlineKeyboardButton(text="📷 Анкеты с фото", callback_data="app:0"),
                InlineKeyboardButton(text="🎬 Анкеты с видео", callback_data="avp:0"),
            ],
            [InlineKeyboardButton(text="🔗 Реферальные ссылки в био", callback_data="rbio:0")],
            [
                InlineKeyboardButton(text="🔄 Обновить", callback_data="stats_refresh"),
                InlineKeyboardButton(text="❌ Закрыть", callback_data="admin_close"),
            ],
        ]
    )


def _fmt_user_label(row: dict) -> str:
    """Красивая подпись пользователя для топов."""
    username = row.get("username")
    name = row.get("name")
    user_id = row.get("owner_id") or row.get("referrer_id") or row.get("user_id")

    if username:
        return f"@{username}"
    if name:
        return f"{name} (id {user_id})"
    return f"id {user_id}"


async def _build_stats_text() -> str:
    """Собирает текст статистики.

    Переписана под текущего бота: вместо кружков и монет — анкеты, оценки,
    симпатии и премиум. Общие цифры (запуски, пользователи) берутся из
    db.get_extended_stats(), всё про знакомства — из dating_db.admin_stats().
    """
    st = await db.get_extended_stats()
    ds = await dating_db.admin_stats()

    cooldown = config.force_sub_cooldown_hours
    after_views = config.force_sub_after_views
    op_state = "ВКЛ" if config.force_subscription else "ВЫКЛ"

    users_real = st["users_total"] or 1
    anketa_rate = round(ds["profiles"] / users_real * 100, 1)

    lines = [
        "📊 <b>СТАТИСТИКА БОТА</b>",
        "",
        "🚀 <b>Запуски бота</b>",
        f"• Всего нажатий /start: <b>{st['starts_total']}</b>",
        f"• Сегодня: <b>{st['starts_day']}</b> · за 7 дней: <b>{st['starts_week']}</b>",
        f"• Уникальных запустивших: <b>{st['starts_unique']}</b> "
        f"(сегодня {st['starts_unique_day']})",
        "",
        "👥 <b>Пользователи</b>",
        f"• Всего в базе: <b>{st['users_all']}</b>",
        f"• Реальных: <b>{st['users_total']}</b>"
        + (f" (+{st['users_seed']} тестовых)" if st["users_seed"] else ""),
        f"• Новых: сегодня <b>{st['users_new_day']}</b> · "
        f"за 7 дней <b>{st['users_new_week']}</b> · за 30 дней <b>{st['users_new_month']}</b>",
        f"• Пришли по рефералке: <b>{st['users_from_refs']}</b> ({st['ref_rate']}%)",
        f"• Забанено: <b>{st['users_banned']}</b>",
        "",
        "🪪 <b>Анкеты</b>",
        f"• Заполнено: <b>{ds['profiles']}</b> из {st['users_total']} ({anketa_rate}%)",
        f"• Анкет с фото: <b>{ds['photo_profiles']}</b> · с видео: <b>{ds['video_profiles']}</b>",
        f"• Показываются: <b>{ds['profiles_active']}</b> · "
        f"скрыто: <b>{ds['profiles'] - ds['profiles_active']}</b>",
        f"• Парней: <b>{ds['profiles_male']}</b> · девушек: <b>{ds['profiles_female']}</b>",
        f"• Активны за сутки: <b>{ds['profiles_day']}</b>",
    ]

    if config.moderation_enabled:
        lines.append(f"• Ждут модерации: <b>{ds['moderation']}</b>")

    lines += [
        "",
        "🔥 <b>Активность в ленте</b>",
        f"• Смотрели анкеты сегодня (DAU): <b>{ds['dau']}</b>",
        f"• За 7 дней (WAU): <b>{ds['wau']}</b> · за 30 дней (MAU): <b>{ds['mau']}</b>",
        f"• Просмотров анкет: <b>{ds['views']}</b>",
        f"• Сегодня: <b>{ds['views_day']}</b> · за 7 дней: <b>{ds['views_week']}</b>",
        "",
        "❤️ <b>Оценки и симпатии</b>",
        f"• Лайков: <b>{ds['likes']}</b> (сегодня {ds['likes_day']})",
        f"• Дизлайков: <b>{ds['skips']}</b>",
        f"• Доля лайков: <b>{ds['like_rate']}%</b>",
        f"• Взаимных симпатий: <b>{ds['matches']}</b> (сегодня {ds['matches_day']})",
        f"• Лайков без ответа: <b>{ds['pending_likes']}</b>",
        f"• Сообщений с лайком: <b>{ds['messages']}</b>",
        f"• Жалоб: <b>{ds['complaints']}</b>",
        "",
        "⭐ <b>Премиум</b>",
        f"• Активных подписок: <b>{ds['premium']}</b>",
        f"• Тарифы (звёзд): неделя {config.premium_price_week} · месяц {config.premium_price_month}",
        f"• Лимит анкет в сутки: <b>{config.daily_profile_limit}</b>",
        "",
        "🎯 <b>Задания и рефералы</b>",
        f"• Выполнено заданий: <b>{st['tasks_done']}</b>",
        "• VIP за ссылку в био и подписку: <b>24 часа</b> (один раз)",
        "",
        "📢 <b>Обязательная подписка</b>",
        f"• Свои каналы: <b>{op_state}</b> · показ после <b>{after_views}</b> просмотров · "
        f"таймаут <b>{cooldown} ч</b>",
        f"• Всего показов ОП: <b>{st['gate_shown_total']}</b>",
        f"• Прошли проверку: <b>{st['gate_passed_users']}</b>",
        f"• Заблокированы прямо сейчас: <b>{st['gate_pending_users']}</b>",
    ]

    if ds["top_liked"]:
        lines += ["", "🏆 <b>Топ анкет по лайкам</b>"]
        for i, row in enumerate(ds["top_liked"], 1):
            lines.append(f"{i}. {_fmt_user_label(row)} — {row['likes']} ❤️")

    if st["top_referrers"]:
        lines += ["", "🤝 <b>Топ по приглашениям</b>"]
        for i, row in enumerate(st["top_referrers"], 1):
            lines.append(f"{i}. {_fmt_user_label(row)} — {row['invited']} чел.")

    return "\n".join(lines)


@router.callback_query(F.data.regexp(r"^starts24:[0-9]{1,9}$"))
async def cb_recent_bot_starters(callback: CallbackQuery) -> None:
    message = callback.message
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return
    if not isinstance(message, Message) or message.chat.type != "private":
        await safe_answer(callback, "Открой статистику в личном чате с ботом.", show_alert=True)
        return
    await safe_answer(callback)

    page_size = 15
    requested_page = int(callback.data.split(":")[1])
    total, page, users = await db.recent_bot_starters_page(requested_page, page_size)
    pages = max(1, (total + page_size - 1) // page_size)
    lines = [f"🚀 <b>Запустили бота за последние 24 часа</b> · <b>{total}</b>", ""]
    for user in users:
        name = esc((user["name"] or user["telegram_first_name"] or "Имя неизвестно")[:60])
        age = esc(user["age"]) if user["age"] is not None else "возраст не указан"
        username = esc(user["username"])
        user_id = user["user_id"]
        link = (
            f'<a href="https://t.me/{username}">@{username}</a>' if username
            else f'<a href="tg://user?id={user_id}">Telegram</a> · <code>{user_id}</code>'
        )
        lines.append(f"<b>{name}</b> · {age} · {link}")
    if not users:
        lines.append("За последние 24 часа запусков не было.")

    rows = []
    if pages > 1:
        navigation = []
        if page > 0:
            navigation.append(InlineKeyboardButton(text="⬅️", callback_data=f"starts24:{page - 1}"))
        navigation.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="acnoop"))
        if page + 1 < pages:
            navigation.append(InlineKeyboardButton(text="➡️", callback_data=f"starts24:{page + 1}"))
        rows.append(navigation)
    rows.append([InlineKeyboardButton(text="« К статистике", callback_data="stats_refresh")])

    try:
        await message.edit_text(
            "\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
            parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message.lower():
            raise


@router.callback_query(F.data.regexp(r"^rbio:[0-9]{1,9}$"))
async def cb_ref_bio_users(callback: CallbackQuery) -> None:
    message = callback.message
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return
    if not isinstance(message, Message) or message.chat.type != "private":
        await safe_answer(callback, "Открой статистику в личном чате с ботом.", show_alert=True)
        return
    await safe_answer(callback)

    page_size = 15
    total, page, users = await db.ref_bio_users_page(int(callback.data.split(":")[1]), page_size)
    pages = max(1, (total + page_size - 1) // page_size)
    lines = [
        "🔗 <b>Реферальные ссылки в био Telegram</b>",
        f"Найдено по последней проверке: <b>{total}</b>",
    ]
    rows = []
    if users:
        lines.append("")
        for number, user in enumerate(users, page * page_size + 1):
            name = esc((user["name"] or "Без имени")[:40])
            username = f" · @{esc(user['username'])}" if user["username"] else ""
            lines.append(f"{number}. <b>{name}</b>{username} · <code>{user['user_id']}</code>")
            lines.append(f"    Проверено: {_fmt_date(user['checked_at'])}")
    else:
        lines.extend(["", "Пока ни одной подтверждённой ссылки."])
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"rbio:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="acnoop"))
        if page + 1 < pages:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"rbio:{page + 1}"))
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="« К статистике", callback_data="stats_refresh")])

    try:
        await message.edit_text(
            "\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML",
        )
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message.lower():
            raise


# ==========================================================================
# АНКЕТЫ С ФОТО И ВИДЕО (/photos, /videos)
# ==========================================================================

ADMIN_MEDIA_LISTS = {
    "photo": ("📷", "фото", "app", "apv"),
    "video": ("🎬", "видео", "avp", "avv"),
}


def _media_date(profile: dict) -> str:
    if profile["media_added_at"] is not None:
        return f"📅 Добавлено {_fmt_date(profile['media_added_at'])}"
    return f"📅 Регистрация {_fmt_date(profile['created_at'])} (дата загрузки неизвестна)"


async def _show_media_profiles(
    message: Message, kind: str, page: int, oldest_first: bool = False, *, edit: bool = False,
) -> None:
    icon, label, list_callback, view_callback = ADMIN_MEDIA_LISTS[kind]
    order = ":old" if oldest_first else ""
    page_size = max(1, min(config.admin_circles_per_page, 20))
    total, page, profiles = await dating_db.admin_media_profiles_page(
        kind, page, page_size, oldest_first=oldest_first,
    )
    pages = max(1, (total + page_size - 1) // page_size)
    lines = [f"{icon} <b>Анкеты с {label}</b>"]
    rows = []

    if not profiles:
        lines += ["", f"Анкет с {label} пока нет."]
    else:
        lines += [f"Всего: <b>{total}</b> · страница <b>{page + 1}/{pages}</b>", ""]
        for number, profile in enumerate(profiles, page * page_size + 1):
            user_id = profile["user_id"]
            name = (profile["name"] or "Без имени")[:40]
            username = f" · @{esc(profile['username'])}" if profile["username"] else ""
            status = {
                dating_db.MOD_PENDING: "на модерации",
                dating_db.MOD_REJECTED: "отклонена",
            }.get(profile["moderation"], "активна" if profile["is_active"] else "скрыта")
            if profile["banned"]:
                status = "пользователь забанен"
            lines.append(f"{number}. <b>{esc(name)}</b>, {profile['age'] or '—'}{username}")
            lines.append(f"    ID <code>{user_id}</code> · {status}")
            lines.append(f"    {_media_date(profile)}")
            rows.append([InlineKeyboardButton(
                text=f"{icon} {number}. {name}", callback_data=f"{view_callback}:{user_id}:{page}{order}",
            )])

        if pages > 1:
            nav = []
            if page > 0:
                nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"{list_callback}:{page - 1}{order}"))
            nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="acnoop"))
            if page + 1 < pages:
                nav.append(InlineKeyboardButton(text="➡️", callback_data=f"{list_callback}:{page + 1}{order}"))
            rows.append(nav)

        rows.append([InlineKeyboardButton(
            text="Сначала новые" if oldest_first else "Сначала старые",
            callback_data=f"{list_callback}:0" if oldest_first else f"{list_callback}:0:old",
        )])

    rows.append([InlineKeyboardButton(text="« В админку", callback_data="admin_back")])
    text = "\n".join(lines)
    keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
    if edit and message.text is not None:
        try:
            await message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in exc.message.lower():
                return
    await message.answer(text, reply_markup=keyboard, parse_mode="HTML")


@router.message(Command("photos", "videos"))
async def cmd_media_profiles(message: Message, command: CommandObject) -> None:
    if not _is_admin(message.from_user.id):
        await message.answer("⛔ У вас нет доступа к этой команде.")
        return
    await _show_media_profiles(message, "photo" if command.command == "photos" else "video", 0)


@router.callback_query(F.data.regexp(r"^(app|avp):[0-9]{1,9}(:old)?$"))
async def cb_media_profiles_page(callback: CallbackQuery) -> None:
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return
    await safe_answer(callback)
    if isinstance(callback.message, Message):
        prefix, page, *order = callback.data.split(":")
        await _show_media_profiles(callback.message, "photo" if prefix == "app" else "video",
                                   int(page), bool(order), edit=True)


@router.callback_query(F.data.regexp(r"^(apv|avv):-?[0-9]{1,18}:[0-9]{1,9}(:old)?$"))
async def cb_media_profile(callback: CallbackQuery, bot: Bot) -> None:
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return
    if not isinstance(callback.message, Message):
        await safe_answer(callback)
        return
    prefix, raw_user_id, page, *order = callback.data.split(":")
    kind = "photo" if prefix == "apv" else "video"
    _, label, list_callback, _ = ADMIN_MEDIA_LISTS[kind]
    user_id = int(raw_user_id)
    profile = await dating_db.get_profile(user_id)
    if not profile or not profile["anketa_done"] or not profile[dating_db.ADMIN_MEDIA_FIELDS[kind]]:
        await safe_answer(callback, f"У этой анкеты больше нет {label}.", show_alert=True)
        await _show_media_profiles(callback.message, kind, int(page), bool(order), edit=True)
        return

    await safe_answer(callback)
    from handlers.dating import format_profile, is_invalid_profile_media, send_anketa_card

    caption = f"{format_profile(profile)}\n\nID <code>{user_id}</code>\n{_media_date(profile)}"
    order_suffix = ":old" if order else ""
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="« К списку", callback_data=f"{list_callback}:{page}{order_suffix}")
    ]])
    try:
        await send_anketa_card(bot, callback.message.chat.id, profile, caption, keyboard)
    except TelegramBadRequest as exc:
        if not is_invalid_profile_media(exc):
            raise
        await callback.message.answer(f"⚠️ Это {label} недоступно.", reply_markup=keyboard)


# ==========================================================================
# ВСЕ КРУЖКИ: ПАГИНАЦИЯ, ПРОСМОТР, УДАЛЕНИЕ, ЗАКРЕПЛЕНИЕ (/circles)
# ==========================================================================

class AdminCircleStates(StatesGroup):
    waiting_pin_number = State()


def _fmt_date(ts: int | None) -> str:
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M")


def _circle_owner_label(circle: dict) -> str:
    username = circle.get("username")
    name = circle.get("name")
    owner_id = circle.get("owner_id")

    if username:
        label = f"@{username}"
    elif name:
        label = str(name)
    else:
        label = "без имени"

    marks = ""
    if circle.get("banned"):
        marks += " 🚫"
    if circle.get("is_seed"):
        marks += " 🌱"

    return f"{label} (id <code>{owner_id}</code>){marks}"


async def _render_circles_page(page: int) -> tuple[str, InlineKeyboardMarkup]:
    """Готовит текст и клавиатуру одной страницы списка кружков."""
    per_page = max(1, config.admin_circles_per_page)
    total = await db.admin_count_circles()
    pages = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(page, pages - 1))

    circles = await db.admin_get_circles_page(per_page, page * per_page)

    if not circles:
        text = "📹 <b>Все кружки</b>\n\nКружков пока нет."
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="« В админку", callback_data="admin_back")]
            ]
        )
        return text, kb

    first = page * per_page + 1
    last = page * per_page + len(circles)

    lines = [
        "📹 <b>Все кружки</b>",
        f"Всего: <b>{total}</b> · страница <b>{page + 1}/{pages}</b> "
        f"(показаны {first}–{last})",
        "",
    ]

    rows: list[list[InlineKeyboardButton]] = []

    for index, circle in enumerate(circles, start=first):
        kid = circle["kruzhok_id"]
        pin = circle.get("pin_order") or 0
        pin_mark = f" · 📌 <b>#{pin}</b>" if pin else ""

        lines.append(
            f"<b>{index}.</b> кружок <code>#{kid}</code>{pin_mark}\n"
            f"👤 {_circle_owner_label(circle)}\n"
            f"👀 {circle['views']} · ❤️ {circle['likes']} · 👎 {circle['dislikes']} · "
            f"📅 {_fmt_date(circle.get('created_at'))}"
        )
        lines.append("")

        row = [
            InlineKeyboardButton(text=f"▶️ #{kid}", callback_data=f"acs:{kid}:{page}"),
            InlineKeyboardButton(
                text=("📌 изменить" if pin else "📌 закрепить"),
                callback_data=f"acpin:{kid}:{page}",
            ),
            InlineKeyboardButton(text="🗑", callback_data=f"acd:{kid}:{page}"),
        ]
        if pin:
            row.insert(2, InlineKeyboardButton(text="📍 снять", callback_data=f"acunpin:{kid}:{page}"))
        rows.append(row)

    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"acp:{page - 1}"))
    nav.append(
        InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="acnoop")
    )
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"acp:{page + 1}"))
    rows.append(nav)

    rows.append([
        InlineKeyboardButton(text="📌 Закреплённые", callback_data="acpinned"),
        InlineKeyboardButton(text="🔄", callback_data=f"acp:{page}"),
    ])
    rows.append([InlineKeyboardButton(text="« В админку", callback_data="admin_back")])

    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_circles_page(message: Message, page: int, edit: bool = True) -> None:
    """Показывает (или обновляет) страницу списка кружков."""
    text, kb = await _render_circles_page(page)

    if edit:
        try:
            await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
            return
        except Exception:
            pass

    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.message(Command("circles"))
async def cmd_circles(message: Message) -> None:
    """Список всех кружков бота с пагинацией."""
    if not _is_admin(message.from_user.id):
        await message.answer("⛔ У вас нет доступа к этой команде.")
        return

    await _show_circles_page(message, 0, edit=False)


@router.callback_query(F.data.startswith("acp:"))
async def cb_circles_page(callback: CallbackQuery) -> None:
    """Переключение страниц списка кружков."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    await safe_answer(callback)
    page = int(callback.data.split(":")[1])
    await _show_circles_page(callback.message, page)


@router.callback_query(F.data == "acnoop")
async def cb_circles_noop(callback: CallbackQuery) -> None:
    await safe_answer(callback)


@router.callback_query(F.data.startswith("acs:"))
async def cb_circle_show(callback: CallbackQuery, bot: Bot) -> None:
    """Показать сам кружок админу."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    _, kid_str, page_str = callback.data.split(":")
    kid = int(kid_str)

    circle = await db.admin_get_circle(kid)
    if not circle:
        await safe_answer(callback, "Кружок не найден (возможно, уже удалён)", show_alert=True)
        await _show_circles_page(callback.message, int(page_str))
        return

    await safe_answer(callback)

    pin = circle.get("pin_order") or 0
    caption = (
        f"📹 Кружок <code>#{kid}</code>" + (f" · 📌 <b>#{pin}</b>" if pin else "") + "\n"
        f"👤 {_circle_owner_label(circle)}\n"
        f"👀 {circle['views']} · ❤️ {circle['likes']} · 👎 {circle['dislikes']}\n"
        f"📅 {_fmt_date(circle.get('created_at'))}"
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=("📌 Изменить номер" if pin else "📌 Закрепить"),
                    callback_data=f"acpin:{kid}:{page_str}",
                ),
                InlineKeyboardButton(text="🗑 Удалить", callback_data=f"acd:{kid}:{page_str}"),
            ],
            [InlineKeyboardButton(text="« К списку", callback_data=f"acp:{page_str}")],
        ]
    )

    try:
        await bot.send_video_note(callback.message.chat.id, circle["video_id"])
    except Exception as e:
        logger.warning("Не удалось отправить кружок #%s админу: %s", kid, e)
        caption += "\n\n⚠️ Видео недоступно (битый file_id)."

    await callback.message.answer(caption, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("acd:"))
async def cb_circle_delete_confirm(callback: CallbackQuery) -> None:
    """Подтверждение удаления одного кружка."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    _, kid_str, page_str = callback.data.split(":")
    kid = int(kid_str)

    circle = await db.admin_get_circle(kid)
    if not circle:
        await safe_answer(callback, "Кружок не найден", show_alert=True)
        await _show_circles_page(callback.message, int(page_str))
        return

    await safe_answer(callback)

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text=f"⚠️ Да, удалить #{kid}",
                callback_data=f"acdy:{kid}:{page_str}",
            )],
            [InlineKeyboardButton(text="❌ Отмена", callback_data=f"acp:{page_str}")],
        ]
    )

    text = (
        f"🗑 <b>Удалить кружок</b> <code>#{kid}</code>?\n\n"
        f"👤 {_circle_owner_label(circle)}\n"
        f"👀 {circle['views']} · ❤️ {circle['likes']} · 👎 {circle['dislikes']}\n\n"
        "Вместе с кружком удалятся его реакции и просмотры. Отменить нельзя."
    )

    try:
        await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        await callback.message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("acdy:"))
async def cb_circle_delete_execute(callback: CallbackQuery) -> None:
    """Удаление одного кружка."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    _, kid_str, page_str = callback.data.split(":")
    kid = int(kid_str)

    deleted = await db.admin_delete_kruzhok(kid)
    if deleted:
        await safe_answer(callback, f"✅ Кружок #{kid} удалён", show_alert=True)
        logger.info("Админ %s удалил кружок #%s", callback.from_user.id, kid)
    else:
        await safe_answer(callback, "Кружок не найден", show_alert=True)

    await _show_circles_page(callback.message, int(page_str))


@router.callback_query(F.data.startswith("acunpin:"))
async def cb_circle_unpin(callback: CallbackQuery) -> None:
    """Снять закрепление с кружка."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    _, kid_str, page_str = callback.data.split(":")
    kid = int(kid_str)

    await db.admin_set_pin_order(kid, 0)
    await safe_answer(callback, f"📍 Кружок #{kid} откреплён")
    await _show_circles_page(callback.message, int(page_str))


@router.callback_query(F.data.startswith("acpin:"))
async def cb_circle_pin_ask(callback: CallbackQuery, state: FSMContext) -> None:
    """Спрашивает номер, под которым закрепить кружок."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    _, kid_str, page_str = callback.data.split(":")
    kid = int(kid_str)

    circle = await db.admin_get_circle(kid)
    if not circle:
        await safe_answer(callback, "Кружок не найден", show_alert=True)
        return

    await safe_answer(callback)
    await state.set_state(AdminCircleStates.waiting_pin_number)
    await state.update_data(pin_kruzhok_id=kid, pin_page=int(page_str))

    pinned = await db.admin_get_pinned_circles()
    current = circle.get("pin_order") or 0

    text = (
        f"📌 <b>Закрепление кружка</b> <code>#{kid}</code>\n\n"
        f"Текущий номер: <b>{current or 'не закреплён'}</b>\n"
        f"Сейчас закреплено кружков: <b>{len(pinned)}</b>\n\n"
        "Пришли номер, под которым показывать кружок:\n"
        "• <b>1</b> — показывать первым, <b>2</b> — вторым и т.д.\n"
        "• <b>0</b> — снять закрепление\n\n"
        "Первые два номера также показываются новичкам после /start. "
        "Если слот задан через /pinonboard, он имеет приоритет.\n\n"
        "Если номер занят, остальные закреплённые сдвинутся вниз.\n"
        "Отмена — /cancel"
    )

    await callback.message.answer(text, parse_mode="HTML")


@router.message(AdminCircleStates.waiting_pin_number, Command("cancel"))
async def cb_circle_pin_cancel(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    page = data.get("pin_page", 0)
    await state.clear()
    await message.answer("❌ Закрепление отменено.")
    await _show_circles_page(message, page, edit=False)


@router.message(AdminCircleStates.waiting_pin_number)
async def process_pin_number(message: Message, state: FSMContext) -> None:
    """Применяет введённый номер закрепления."""
    if not _is_admin(message.from_user.id):
        await state.clear()
        return

    raw = (message.text or "").strip()
    if not raw.lstrip("-").isdigit():
        await message.answer("❌ Нужно прислать число. 0 — снять закрепление, /cancel — отмена.")
        return

    position = int(raw)
    if position < 0:
        await message.answer("❌ Номер не может быть отрицательным.")
        return

    data = await state.get_data()
    kid = data.get("pin_kruzhok_id")
    page = data.get("pin_page", 0)
    await state.clear()

    if kid is None:
        await message.answer("❌ Не понял, какой кружок закреплять. Открой /circles заново.")
        return

    ok = await db.admin_set_pin_order(int(kid), position)
    if not ok:
        await message.answer("❌ Кружок не найден (возможно, уже удалён).")
        await _show_circles_page(message, page, edit=False)
        return

    if position == 0:
        await message.answer(f"📍 Кружок <code>#{kid}</code> откреплён.", parse_mode="HTML")
    else:
        circle = await db.admin_get_circle(int(kid))
        actual = (circle or {}).get("pin_order", position)
        await message.answer(
            f"📌 Кружок <code>#{kid}</code> закреплён под номером <b>#{actual}</b>.\n"
            "Он будет показываться в ленте раньше остальных.",
            parse_mode="HTML",
        )

    logger.info("Админ %s установил pin_order=%s для кружка #%s",
                message.from_user.id, position, kid)

    await _show_circles_page(message, page, edit=False)


@router.callback_query(F.data == "acpinned")
async def cb_pinned_list(callback: CallbackQuery) -> None:
    """Список закреплённых кружков в порядке показа."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    await safe_answer(callback)
    pinned = await db.admin_get_pinned_circles()

    if not pinned:
        text = "📌 <b>Закреплённые кружки</b>\n\nПока ничего не закреплено."
        rows = [[InlineKeyboardButton(text="« К списку", callback_data="acp:0")]]
    else:
        lines = ["📌 <b>Закреплённые кружки</b>", "", "Показываются в этом порядке:", ""]
        rows = []
        for circle in pinned:
            kid = circle["kruzhok_id"]
            lines.append(
                f"<b>#{circle['pin_order']}</b> — кружок <code>#{kid}</code> · "
                f"{_circle_owner_label(circle)}"
            )
            rows.append([
                InlineKeyboardButton(text=f"📌 #{circle['pin_order']} → изменить",
                                     callback_data=f"acpin:{kid}:0"),
                InlineKeyboardButton(text="📍 снять", callback_data=f"acunpin:{kid}:0"),
            ])
        text = "\n".join(lines)
        rows.append([InlineKeyboardButton(text="🧹 Снять все", callback_data="acunpinall")])
        rows.append([InlineKeyboardButton(text="« К списку", callback_data="acp:0")])

    kb = InlineKeyboardMarkup(inline_keyboard=rows)

    try:
        await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        await callback.message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "acunpinall")
async def cb_unpin_all(callback: CallbackQuery) -> None:
    """Снимает закрепление со всех кружков."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    count = await db.admin_unpin_all()
    await safe_answer(callback, f"🧹 Откреплено кружков: {count}", show_alert=True)
    await _show_circles_page(callback.message, 0)


# ==========================================================================
# УПРАВЛЕНИЕ ОБЯЗАТЕЛЬНОЙ ПОДПИСКОЙ
# ==========================================================================

@router.message(Command("gate"))
async def cmd_gate_info(message: Message) -> None:
    """Показывает текущие настройки обязательной подписки."""
    if not _is_admin(message.from_user.id):
        return

    text = (
        "📢 <b>Обязательная подписка</b>\n\n"
        f"• Первый показ: после <b>{config.force_sub_after_views}</b> просмотров кружков\n"
        f"• Повторный показ: через <b>{config.force_sub_cooldown_hours} ч</b> "
        "после последней успешной проверки\n"
        f"• Свои каналы (FORCE_SUBSCRIPTION): "
        f"<b>{'ВКЛ' if config.force_subscription else 'ВЫКЛ'}</b>, "
        f"каналов в списке: <b>{len(config.channels)}</b>\n"
        f"• Авто-снятие залипшей блокировки: <b>{config.gate_pending_ttl_minutes} мин</b>\n\n"
        "Рекламные сети:\n"
        f"• Flyer: {'вкл' if config.flyer_api_key else 'выкл'}\n"
        f"• SubGram: {'вкл' if config.subgram_api_key else 'выкл'}\n"
        f"• BotoHub: {'вкл' if config.botohub_api_key else 'выкл'}\n\n"
        "Настраивается в .env:\n"
        "<code>FORCE_SUB_AFTER_VIEWS</code>, <code>FORCE_SUB_COOLDOWN_HOURS</code>\n\n"
        "Команды:\n"
        "/gatereset user_id — сбросить состояние ОП пользователя\n"
        "/subon, /suboff, /substatus — свои каналы"
    )
    await message.answer(text, parse_mode="HTML")


@router.message(Command("gatereset"))
async def cmd_gate_reset(message: Message) -> None:
    """Сбрасывает состояние обязательной подписки у пользователя."""
    if not _is_admin(message.from_user.id):
        return

    parts = message.text.split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Использование: /gatereset user_id")
        return

    target_id = int(parts[1])
    await db.gate_reset_user(target_id)
    await message.answer(
        f"✅ Состояние обязательной подписки для {target_id} сброшено.\n"
        f"Пользователь снова получит ОП после {config.force_sub_after_views} просмотров."
    )


# ==========================================================================
# УДАЛЕНИЕ ПОЛЬЗОВАТЕЛЯ (/deluser)
# ==========================================================================

def _user_label(user: dict) -> str:
    """Подпись пользователя для сообщений админки."""
    username = user.get("username")
    name = user.get("name")

    if username:
        return f"@{username}"
    if name:
        return str(name)
    return f"id {user.get('user_id')}"


def _delete_user_confirm_kb(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text=f"⚠️ Да, удалить {user_id}",
                callback_data=f"deluser_yes:{user_id}",
            )],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="deluser_no")],
        ]
    )


async def _ask_delete_user(message: Message, target: dict) -> None:
    """Показывает сводку по пользователю и просит подтверждения."""
    user_id = target["user_id"]
    summary = await db.admin_get_user_summary(user_id)

    if summary is None:
        await message.answer("❌ Пользователь не найден.")
        return

    text = (
        f"🗑 <b>Удалить пользователя</b> <code>{user_id}</code>?\n\n"
        f"👤 {_user_label(summary)}\n"
        f"💰 Монет: <b>{summary.get('coins', 0)}</b>\n"
        f"📹 Кружков: <b>{summary['circles']}</b>\n"
        f"👀 Просмотрел: <b>{summary['views_made']}</b> · "
        f"его смотрели: <b>{summary['views_received']}</b>\n"
        f"❤️ Получено лайков: <b>{summary['likes_received']}</b>\n"
        f"🤝 Пригласил: <b>{summary['referrals']}</b>\n\n"
        "Будут удалены: анкета, все кружки, просмотры, реакции, задания, "
        "покупки и состояние обязательной подписки.\n"
        "У приглашённых им людей просто пропадёт отметка о пригласившем.\n\n"
        "⚠️ <b>Отменить это нельзя.</b>"
    )

    await message.answer(
        text,
        reply_markup=_delete_user_confirm_kb(user_id),
        parse_mode="HTML",
    )


@router.message(Command("deluser"))
async def cmd_delete_user(message: Message) -> None:
    """Удаление пользователя по id или @username."""
    if not _is_admin(message.from_user.id):
        await message.answer("⛔ У вас нет доступа к этой команде.")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer(
            "Использование:\n"
            "<code>/deluser 123456789</code>\n"
            "<code>/deluser @username</code>\n\n"
            "Показывает, что именно будет удалено, и просит подтверждения.",
            parse_mode="HTML",
        )
        return

    query = parts[1].strip()
    target = await db.admin_find_user(query)

    if target is None:
        await message.answer(
            f"❌ Пользователь <code>{query}</code> не найден в базе.",
            parse_mode="HTML",
        )
        return

    if target["user_id"] in config.admin_ids:
        await message.answer("⛔ Нельзя удалить администратора бота.")
        return

    await _ask_delete_user(message, target)


@router.callback_query(F.data.startswith("deluser_yes:"))
async def cb_delete_user_confirm(callback: CallbackQuery) -> None:
    """Подтверждённое удаление пользователя."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    user_id = int(callback.data.split(":")[1])

    if user_id in config.admin_ids:
        await safe_answer(callback, "⛔ Нельзя удалить администратора", show_alert=True)
        return

    summary = await db.admin_delete_user(user_id)

    if summary is None:
        await safe_answer(callback, "Пользователь уже удалён", show_alert=True)
        return

    await safe_answer(callback, "✅ Пользователь удалён", show_alert=True)
    logger.info(
        "Админ %s удалил пользователя %s (кружков: %s)",
        callback.from_user.id, user_id, summary["circles"],
    )

    text = (
        f"✅ <b>Пользователь удалён</b>\n\n"
        f"👤 {_user_label(summary)} (<code>{user_id}</code>)\n"
        f"📹 Удалено кружков: <b>{summary['circles']}</b>\n"
        f"👀 Удалено просмотров: <b>{summary['views_made'] + summary['views_received']}</b>\n"
        f"🤝 Отвязано приглашённых: <b>{summary['referrals']}</b>"
    )

    try:
        await callback.message.edit_text(text, parse_mode="HTML")
    except Exception:
        await callback.message.answer(text, parse_mode="HTML")


@router.callback_query(F.data == "deluser_no")
async def cb_delete_user_cancel(callback: CallbackQuery) -> None:
    """Отмена удаления пользователя."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    await safe_answer(callback, "Отменено")
    try:
        await callback.message.edit_text("❌ Удаление отменено.")
    except Exception:
        pass


@router.callback_query(F.data.startswith("deluser_ask:"))
async def cb_delete_user_ask(callback: CallbackQuery) -> None:
    """Запрос подтверждения удаления из списка пользователей."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    user_id = int(callback.data.split(":")[1])

    if user_id in config.admin_ids:
        await safe_answer(callback, "⛔ Нельзя удалить администратора", show_alert=True)
        return

    target = await db.get_user(user_id)
    if target is None:
        await safe_answer(callback, "Пользователь не найден", show_alert=True)
        return

    await safe_answer(callback)
    await _ask_delete_user(callback.message, dict(target))


# ==========================================================================
# КАРТОЧКА ПОЛЬЗОВАТЕЛЯ (/user)
# ==========================================================================

def _fmt_ago(ts: int | None) -> str:
    """Человекочитаемое 'сколько времени назад'."""
    if not ts:
        return "никогда"

    delta = int(datetime.now().timestamp()) - ts
    if delta < 60:
        return "только что"
    if delta < 3600:
        return f"{delta // 60} мин назад"
    if delta < 86400:
        return f"{delta // 3600} ч назад"
    if delta < 30 * 86400:
        return f"{delta // 86400} дн назад"
    return _fmt_date(ts)


def _user_card_kb(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📹 Его кружки", callback_data=f"ucircles:{user_id}"),
                InlineKeyboardButton(text="🔄 Обновить", callback_data=f"ucard:{user_id}"),
            ],
            [
                InlineKeyboardButton(text="🚫 Бан", callback_data=f"uban:{user_id}"),
                InlineKeyboardButton(text="✅ Разбан", callback_data=f"uunban:{user_id}"),
            ],
            [
                InlineKeyboardButton(text="📢 Сбросить ОП", callback_data=f"ugate:{user_id}"),
                InlineKeyboardButton(text="🗑 Удалить", callback_data=f"deluser_ask:{user_id}"),
            ],
        ]
    )


async def _build_user_card(user_id: int) -> str | None:
    """Собирает текст подробной карточки пользователя."""
    st = await db.admin_get_user_stats(user_id)
    if st is None:
        return None

    username = f"@{st['username']}" if st.get("username") else "без юзернейма"
    name = st.get("name") or "—"

    flags = []
    if st.get("banned"):
        flags.append("🚫 забанен")
    if st.get("is_seed"):
        flags.append("🌱 тестовый")
    if st.get("priority"):
        flags.append(f"⭐ приоритет {st['priority']}")
    if st.get("gate_pending"):
        flags.append("⛔ заблокирован ОП")
    if st.get("ads_disabled_until"):
        flags.append("🔕 реклама отключена")

    lines = [
        f"👤 <b>Пользователь</b> <code>{user_id}</code>",
        f"{username} · {name}",
    ]
    if flags:
        lines.append("· ".join(flags))

    lines += [
        "",
        "💰 <b>Баланс и покупки</b>",
        f"• Монет сейчас: <b>{st.get('coins', 0)}</b>",
        f"• Покупок в магазине: <b>{st['purchases']}</b>"
        + (f" на {st['coins_spent_shop']} монет" if st["coins_spent_shop"] else ""),
        f"• Раскрытий авторов: <b>{st['reveals_bought']}</b>",
        f"• Открыто доступов к кружкам: <b>{st['circles_unlocked']}</b>",
        f"• Куплено просмотров: <b>{st['bought_views']}</b>",
        "",
        "📹 <b>Его кружки</b>",
        f"• Загружено: <b>{st['circles']}</b>"
        + (f" (закреплено: {st['circles_pinned']})" if st["circles_pinned"] else ""),
        f"• Последний: {_fmt_ago(st['last_circle_at'])}",
        f"• Просмотров получено: <b>{st['views_received']}</b>",
        f"• Лайков: <b>{st['likes_received']}</b> · дизлайков: <b>{st['dislikes_received']}</b>",
        f"• Место по лайкам: <b>#{st['rank_by_likes']}</b>",
        f"• Его автора раскрыли: <b>{st['revealed_by_others']}</b> раз",
        f"• Анкету смотрели: <b>{st['anketa_views_received']}</b> раз",
        "",
        "👀 <b>Его активность</b>",
        f"• Просмотрел кружков: <b>{st['views_made']}</b> "
        f"(сегодня {st['views_made_day']} · за 7 дней {st['views_made_week']})",
        f"• Поставил: ❤️ <b>{st['likes_given']}</b> · 👎 <b>{st['dislikes_given']}</b>",
        f"• Последний просмотр: {_fmt_ago(st['last_view_at'])}",
        f"• Запусков бота: <b>{st['starts']}</b> (последний {_fmt_ago(st['last_start_at'])})",
        "",
        "✅ <b>Задания</b>",
        f"• Выполнено: <b>{st['tasks_done']}</b>"
        + (f" на {st['tasks_reward_total']} монет" if st["tasks_reward_total"] else ""),
        f"• Подписок на спонсоров: <b>{st['sponsor_subs']}</b>",
        f"• Серия просмотров подряд: <b>{st['streak_days']}</b> дн.",
    ]

    if st["tasks_list"]:
        done = ", ".join(
            (t.get("title") or t["task_id"]) for t in st["tasks_list"][:6]
        )
        lines.append(f"• Что выполнено: {done}")

    if st["purchases_list"]:
        lines += ["", "🛒 <b>Последние покупки</b>"]
        for p in st["purchases_list"]:
            title = p.get("title") or p["item_id"]
            cost = f" — {p['cost']} монет" if p.get("cost") else ""
            lines.append(f"• {title}{cost} ({_fmt_ago(p['purchased_at'])})")

    lines += [
        "",
        "🤝 <b>Рефералы</b>",
        f"• Пригласил: <b>{st['referrals']}</b> чел.",
    ]
    if st.get("referrer_id"):
        ref = st.get("referrer_username") or st["referrer_id"]
        lines.append(f"• Сам пришёл от: {ref} (<code>{st['referrer_id']}</code>)")
    else:
        lines.append("• Пришёл сам (без рефералки)")

    gate_passed = (
        _fmt_ago(st["gate_last_passed"]) if st["gate_last_passed"] else "ни разу"
    )
    lines += [
        "",
        "📢 <b>Обязательная подписка</b>",
        f"• Показов: <b>{st['gate_shown']}</b> · последняя пройдена: {gate_passed}",
        f"• Просмотров с последнего показа: <b>{st['gate_views_since']}</b>",
    ]
    if st.get("gate_pending"):
        source = st.get("gate_provider") or "неизвестно"
        lines.append(f"• ⛔ Сейчас заблокирован (источник: {source})")

    lines += [
        "",
        f"📅 Зарегистрирован: {_fmt_date(st.get('created_at'))} ({_fmt_ago(st.get('created_at'))})",
    ]

    return "\n".join(lines)


async def _send_user_card(message: Message, user_id: int, edit: bool = False) -> None:
    """Отправляет или обновляет карточку пользователя."""
    text = await _build_user_card(user_id)

    if text is None:
        await message.answer("❌ Пользователь не найден в базе.")
        return

    kb = _user_card_kb(user_id)

    if edit:
        try:
            await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
            return
        except Exception:
            pass

    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.message(Command("user"))
async def cmd_user_card(message: Message) -> None:
    """Подробная статистика пользователя по id или @username."""
    if not _is_admin(message.from_user.id):
        await message.answer("⛔ У вас нет доступа к этой команде.")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer(
            "Использование:\n"
            "<code>/user 123456789</code>\n"
            "<code>/user @username</code>\n\n"
            "Показывает баланс, покупки, кружки, просмотры, "
            "выполненные задания и рефералов пользователя.",
            parse_mode="HTML",
        )
        return

    query = parts[1].strip()
    target = await db.admin_find_user(query)

    if target is None:
        await message.answer(
            f"❌ Пользователь <code>{query}</code> не найден в базе.\n"
            "Проверь id или юзернейм (юзернейм сохраняется только если "
            "пользователь запускал бота).",
            parse_mode="HTML",
        )
        return

    await _send_user_card(message, target["user_id"])


@router.callback_query(F.data.startswith("ucard:"))
async def cb_user_card_refresh(callback: CallbackQuery) -> None:
    """Обновление карточки пользователя."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    await safe_answer(callback, "Обновляю...")
    user_id = int(callback.data.split(":")[1])
    await _send_user_card(callback.message, user_id, edit=True)


@router.callback_query(F.data.startswith("ucircles:"))
async def cb_user_circles(callback: CallbackQuery, bot: Bot) -> None:
    """Показывает кружки конкретного пользователя."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    user_id = int(callback.data.split(":")[1])
    circles = await db.admin_get_user_circles(user_id, limit=10)

    if not circles:
        await safe_answer(callback, "У пользователя нет кружков", show_alert=True)
        return

    await safe_answer(callback)

    lines = [f"📹 <b>Кружки пользователя</b> <code>{user_id}</code>", ""]
    rows = []

    for circle in circles:
        kid = circle["kruzhok_id"]
        pin = circle["pin_order"]
        pin_mark = f" · 📌 #{pin}" if pin else ""
        lines.append(
            f"<code>#{kid}</code>{pin_mark} · 👀 {circle['views']} · "
            f"❤️ {circle['likes']} · 👎 {circle['dislikes']} · "
            f"{_fmt_date(circle['created_at'])}"
        )
        rows.append([
            InlineKeyboardButton(text=f"▶️ #{kid}", callback_data=f"acs:{kid}:0"),
            InlineKeyboardButton(text="📌", callback_data=f"acpin:{kid}:0"),
            InlineKeyboardButton(text="🗑", callback_data=f"acd:{kid}:0"),
        ])

    rows.append([InlineKeyboardButton(text="« К карточке", callback_data=f"ucard:{user_id}")])

    await callback.message.answer(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("uban:"))
async def cb_user_ban(callback: CallbackQuery) -> None:
    """Бан пользователя из карточки."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    user_id = int(callback.data.split(":")[1])
    if user_id in config.admin_ids:
        await safe_answer(callback, "⛔ Нельзя забанить администратора", show_alert=True)
        return

    await db.set_banned(user_id, True)
    await safe_answer(callback, "🚫 Пользователь забанен", show_alert=True)
    await _send_user_card(callback.message, user_id, edit=True)


@router.callback_query(F.data.startswith("uunban:"))
async def cb_user_unban(callback: CallbackQuery) -> None:
    """Разбан пользователя из карточки."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    user_id = int(callback.data.split(":")[1])
    await db.set_banned(user_id, False)
    await safe_answer(callback, "✅ Пользователь разбанен", show_alert=True)
    await _send_user_card(callback.message, user_id, edit=True)


@router.callback_query(F.data.startswith("ugate:"))
async def cb_user_gate_reset(callback: CallbackQuery) -> None:
    """Сброс состояния обязательной подписки из карточки."""
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return

    user_id = int(callback.data.split(":")[1])
    await db.gate_reset_user(user_id)
    await safe_answer(callback, "📢 Состояние ОП сброшено", show_alert=True)
    await _send_user_card(callback.message, user_id, edit=True)


# ==========================================================================
# ==========================================================================
# МОДЕРАЦИЯ АНКЕТ И ЖАЛОБЫ
# ==========================================================================
# Перенесено из отдельного модуля handlers/moderation.py, чтобы всё админское
# лежало в одном файле.
#
# Команды: /moderation (/mod), /modstats, /complaints (/reports)
#
# Модерация анкет выключена настройкой MODERATION_ENABLED - анкеты попадают
# в ленту сразу. Код оставлен рабочим: поставьте True, и новые анкеты снова
# начнут уходить на проверку. Жалобы работают всегда.
# ==========================================================================
# ==========================================================================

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
    if not _is_admin(message.from_user.id):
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
    if not _is_admin(message.from_user.id):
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
    if not _is_admin(callback.from_user.id):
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


# ==========================================================================
# ЖАЛОБЫ НА АНКЕТЫ
# ==========================================================================

def complaint_kb(user_id: int) -> InlineKeyboardMarkup:
    """Что можно сделать с анкетой, на которую пожаловались."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🚫 Забанить", callback_data=f"cmp:ban:{user_id}"
                ),
                InlineKeyboardButton(
                    text="🙈 Снять с показа", callback_data=f"cmp:hide:{user_id}"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="✅ Жалобы необоснованы", callback_data=f"cmp:ok:{user_id}"
                )
            ],
            [
                InlineKeyboardButton(
                    text="⏭ Следующая", callback_data="cmp:next"
                )
            ],
        ]
    )


async def send_next_complaint(bot: Bot, chat_id: int, skip: set[int] | None = None) -> None:
    """Показывает следующую анкету с жалобами."""
    queue = await dating_db.complaints_queue(limit=20)
    skip = skip or set()
    queue = [row for row in queue if row["user_id"] not in skip]

    if not queue:
        await bot.send_message(
            chat_id,
            "✅ <b>Жалоб нет</b>\n\nВсе разобраны.",
            parse_mode="HTML",
        )
        return

    item = queue[0]
    user_id = item["user_id"]

    username = item.get("username")
    contact = f"@{esc(username)}" if username else "без username"
    emoji = GENDER_EMOJI.get(item.get("gender") or "", "👤")

    authors = await dating_db.complaint_authors(user_id)
    who = "\n".join(
        f"   • <code>{a['from_id']}</code>"
        + (f" (@{esc(a['username'])})" if a.get("username") else "")
        + f" — {esc(a.get('reason') or 'без причины')}"
        for a in authors
    )

    marks = []
    if item.get("banned"):
        marks.append("🚫 забанен")
    if not item.get("is_active"):
        marks.append("🙈 скрыта")
    status = " · ".join(marks) if marks else "активна"

    text = (
        f"⚠️ <b>Жалобы: {item['complaints']}</b> "
        f"(всего анкет с жалобами: {len(queue)})\n\n"
        f"{emoji} <b>{esc(item.get('name') or 'без имени')}</b>, "
        f"{item.get('age') or '?'}\n"
    )
    if item.get("bio"):
        text += f"📝 {esc(item['bio'])}\n"

    text += (
        f"\n🆔 <code>{user_id}</code>\n"
        f"👤 {contact}\n"
        f"📊 Статус анкеты: {status}"
    )
    reports = f"<b>Кто жаловался:</b>\n{who}"
    full_text = f"{text}\n\n{reports}"
    separate_reports = bool(item.get("dating_photo_id") or item.get("dating_video_id")) and len(full_text) > 1024

    from handlers.dating import is_invalid_profile_media, send_anketa_card

    keyboard = complaint_kb(user_id)
    try:
        await send_anketa_card(bot, chat_id, item, text if separate_reports else full_text, keyboard)
    except TelegramBadRequest as exc:
        if not is_invalid_profile_media(exc):
            raise
        logger.warning("Жалобы: вложение анкеты %s не открывается", user_id)
        await bot.send_message(
            chat_id, full_text + "\n\n⚠️ Вложение анкеты не открывается.",
            reply_markup=keyboard, parse_mode="HTML",
        )
    else:
        if separate_reports:
            await bot.send_message(chat_id, reports, parse_mode="HTML")


@router.message(Command("complaints"))
@router.message(Command("reports"))
async def cmd_complaints(message: Message, bot: Bot) -> None:
    """Очередь жалоб на анкеты и причины жалоб."""
    if not _is_admin(message.from_user.id):
        return

    total = await dating_db.complaints_targets_count()
    if not total:
        await message.answer(
            "✅ <b>Жалоб нет</b>\n\nНикто ни на кого не жаловался.",
            parse_mode="HTML",
        )
        return

    await message.answer(
        f"⚠️ <b>Анкет с жалобами: {total}</b>\n\n"
        "Показываю по одной, начиная с самых частых.",
        parse_mode="HTML",
    )
    await send_next_complaint(bot, message.chat.id)


@router.callback_query(F.data.startswith("cmp:"))
async def cb_complaint(callback: CallbackQuery, bot: Bot) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer()
        return

    parts = callback.data.split(":")
    action = parts[1]
    chat_id = callback.message.chat.id

    if action == "next":
        await callback.answer()
        await send_next_complaint(bot, chat_id)
        return

    user_id = int(parts[2])

    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    if action == "ban":
        await db.set_banned(user_id, True)
        await dating_db.set_active(user_id, False)
        await dating_db.clear_complaints(user_id)
        await callback.answer("Забанен", show_alert=True)
        await bot.send_message(
            chat_id, f"🚫 Пользователь <code>{user_id}</code> заблокирован",
            parse_mode="HTML",
        )
        try:
            await bot.send_message(
                user_id,
                "🚫 <b>Доступ к боту закрыт</b>\n\n"
                "Ваша анкета нарушила правила.",
                parse_mode="HTML",
            )
        except Exception:
            pass

    elif action == "hide":
        await dating_db.clear_profile_media(user_id)
        await dating_db.clear_complaints(user_id)
        await callback.answer("Снята с показа", show_alert=True)
        await bot.send_message(
            chat_id, f"🙈 Анкета <code>{user_id}</code> снята с показа",
            parse_mode="HTML",
        )
        try:
            await bot.send_message(
                user_id,
                "🙈 <b>Ваша анкета снята с показа</b>\n\n"
                "На неё поступили жалобы. Заполните анкету заново — /anketa — "
                "и запишите кружок по правилам.",
                parse_mode="HTML",
            )
        except Exception:
            pass

    elif action == "ok":
        removed = await dating_db.clear_complaints(user_id)
        await callback.answer(f"Снято жалоб: {removed}")
        await bot.send_message(
            chat_id,
            f"✅ Жалобы на <code>{user_id}</code> сняты ({removed} шт.)",
            parse_mode="HTML",
        )

    await send_next_complaint(bot, chat_id)


# ==========================================================================
# ПРЕМИУМ: ВЫДАЧА И СНЯТИЕ ВРУЧНУЮ
# ==========================================================================

async def _resolve_user(arg: str) -> int | None:
    """Понимает и числовой ID, и @username.

    Через @username работает только для тех, кто уже писал боту: своей базы
    юзернеймов у Telegram для ботов нет.
    """
    arg = arg.strip()

    if arg.lstrip("-").isdigit():
        return int(arg)

    username = arg.lstrip("@")
    user = await db.get_user_by_username(username)
    return user["user_id"] if user else None


def _premium_star() -> str:
    """Премиум-звезда для заголовка."""
    from handlers.premium import pe

    return pe(config.icon_perk_badge, "⭐")


def _premium_perks() -> str:
    """Список привилегий берём из handlers/premium.py.

    Один источник на весь бот: иначе экран подписки и это уведомление
    начинают обещать разное — так уже было со строкой «Пиши первым».
    """
    from handlers.premium import perks_text

    return perks_text()


@router.message(Command("givepremium"))
async def cmd_give_premium(message: Message, bot: Bot) -> None:
    """/givepremium <id|@username> <дней> — выдать премиум.

    Если премиум уже есть, срок продлевается, а не сбрасывается.
    """
    if not _is_admin(message.from_user.id):
        return

    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[2].isdigit() or int(parts[2]) <= 0:
        await message.answer(
            "<b>Выдать премиум</b>\n\n"
            "<code>/givepremium &lt;id или @username&gt; &lt;дней&gt;</code>\n\n"
            "Примеры:\n"
            "<code>/givepremium 123456789 30</code>\n"
            "<code>/givepremium @username 7</code>",
            parse_mode="HTML",
        )
        return

    days = int(parts[2])
    user_id = await _resolve_user(parts[1])

    if user_id is None:
        await message.answer(
            f"Пользователь <code>{html.escape(parts[1])}</code> не найден в базе.\n"
            "По @username находятся только те, кто уже запускал бота — "
            "попробуйте по числовому ID.",
            parse_mode="HTML",
        )
        return

    user = await db.get_user(user_id)
    if user is None:
        await message.answer(
            f"Пользователя <code>{user_id}</code> нет в базе. "
            "Он должен хотя бы раз запустить бота.",
            parse_mode="HTML",
        )
        return

    was_active = await economy.is_premium(user_id)
    until = await economy.grant_premium(user_id, days)

    action = "продлён" if was_active else "выдан"
    await message.answer(
        f"⭐ Премиум {action}: <code>{user_id}</code>"
        + (f" (@{html.escape(user['username'])})" if user.get("username") else "")
        + f"\n+{days} дн. · осталось {economy.format_premium_left(until)}",
        parse_mode="HTML",
    )

    try:
        await bot.send_message(
            user_id,
            f"{_premium_star()} <b>Тебе выдали премиум!</b>\n\n"
            f"Действует: <b>{economy.format_premium_left(until)}</b>\n\n"
            + _premium_perks(),
            parse_mode="HTML",
        )
    except Exception as e:
        logger.info("Не удалось уведомить %s о премиуме: %s", user_id, e)
        await message.answer("⚠️ Премиум выдан, но уведомление не доставлено.")


@router.message(Command("delpremium"))
async def cmd_del_premium(message: Message, bot: Bot) -> None:
    """/delpremium <id|@username> — снять премиум."""
    if not _is_admin(message.from_user.id):
        return

    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer(
            "<code>/delpremium &lt;id или @username&gt;</code>", parse_mode="HTML"
        )
        return

    user_id = await _resolve_user(parts[1])
    if user_id is None:
        await message.answer("Пользователь не найден.")
        return

    if not await economy.is_premium(user_id):
        await message.answer(
            f"У <code>{user_id}</code> и так нет активного премиума.",
            parse_mode="HTML",
        )
        return

    await economy.revoke_premium(user_id)
    await message.answer(f"❌ Премиум снят: <code>{user_id}</code>", parse_mode="HTML")

    try:
        await bot.send_message(
            user_id,
            "⭐ Твой премиум больше не активен.\n\n"
            "Оформить снова — раздел «Премиум».",
        )
    except Exception:
        pass


@router.message(Command("premiums"))
async def cmd_premium_list(message: Message) -> None:
    """/premiums — кто сейчас с активной подпиской."""
    if not _is_admin(message.from_user.id):
        return

    now = int(time.time())
    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT user_id, username, name, premium_until
              FROM users
             WHERE COALESCE(premium_until, 0) > ?
             ORDER BY premium_until DESC
             LIMIT 50
            """,
            (now,),
        )
        rows = [dict(r) for r in await cur.fetchall()]

    if not rows:
        await message.answer(
            "Активных подписок нет.\n\n"
            "Выдать: <code>/givepremium &lt;id&gt; &lt;дней&gt;</code>",
            parse_mode="HTML",
        )
        return

    lines = [f"⭐ <b>Активных подписок: {len(rows)}</b>", ""]
    for r in rows:
        label = f"@{html.escape(r['username'])}" if r.get("username") else (
            html.escape(r["name"]) if r.get("name") else "без имени"
        )
        lines.append(
            f"• {label} · <code>{r['user_id']}</code> — "
            f"{economy.format_premium_left(r['premium_until'])}"
        )

    await message.answer("\n".join(lines), parse_mode="HTML")


# ==========================================================================
# ПОЛНЫЙ СБРОС БАЗЫ
# ==========================================================================

@router.message(Command("wipedb"))
async def cmd_wipe_db(message: Message) -> None:
    """/wipedb — полностью очистить базу. Требует подтверждения кнопкой."""
    if not _is_admin(message.from_user.id):
        return

    ds = await dating_db.admin_stats()
    st = await db.get_extended_stats()

    await message.answer(
        "⚠️ <b>ПОЛНАЯ ОЧИСТКА БАЗЫ</b>\n\n"
        "Будут удалены <b>все</b> данные:\n"
        f"• пользователей: {st['users_all']}\n"
        f"• анкет: {ds['profiles']}\n"
        f"• лайков: {ds['likes']} · симпатий: {ds['matches']}\n"
        f"• просмотров анкет: {ds['views']}\n"
        "• задания, покупки, премиум, бусты, жалобы\n\n"
        "Задания и товары магазина как справочники останутся.\n\n"
        "<b>Действие необратимо</b>, но перед очисткой бот сам сделает "
        "копию файла базы — путь придёт следующим сообщением.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text="🗑 Очистить всё", callback_data="wipe:all"
            )],
            [InlineKeyboardButton(
                text="👤 Очистить, но оставить админов",
                callback_data="wipe:keep",
            )],
            [InlineKeyboardButton(text="« Отмена", callback_data="wipe:cancel")],
        ]),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("wipe:"))
async def cb_wipe_db(callback: CallbackQuery) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer()
        return

    action = callback.data.split(":", 1)[1]

    if action == "cancel":
        await callback.answer("Отменено")
        try:
            await callback.message.delete()
        except Exception:
            pass
        return

    await callback.answer("Чищу базу...")
    removed = await maintenance.wipe_all(keep_admins=action == "keep")
    backup = removed.pop("_backup", None)
    total = sum(removed.values())

    lines = "\n".join(f"• {t}: {n}" for t, n in sorted(removed.items(), key=lambda x: -x[1]))

    try:
        await callback.message.edit_text(
            f"🗑 <b>База очищена</b>\n\n"
            f"Удалено записей: <b>{total}</b>\n\n"
            + (lines or "Записей не было.")
            + (
                "\n\nЗаписи админов сохранены."
                if action == "keep"
                else "\n\nУдалены все пользователи, включая админов — "
                     "нажмите /start, чтобы завести себя заново."
            )
            + (f"\n\n💾 Копия базы:\n<code>{html.escape(backup)}</code>" if backup else ""),
            parse_mode="HTML",
        )
    except Exception:
        pass


# ==========================================================================
# СПИСОК ЗАБЛОКИРОВАННЫХ
# ==========================================================================

BANLIST_PAGE = 15


async def _banlist_page(page: int) -> tuple[str, InlineKeyboardMarkup | None]:
    total = await dating_db.banned_count()
    if not total:
        return "✅ <b>Заблокированных нет</b>", None

    pages = (total + BANLIST_PAGE - 1) // BANLIST_PAGE
    page = min(page, pages - 1)
    offset = page * BANLIST_PAGE
    users = await dating_db.banned_users(limit=BANLIST_PAGE, offset=offset)

    lines = [f"🔨 <b>Заблокировано: {total}</b>", ""]
    buttons = []
    for i, user in enumerate(users, start=offset + 1):
        label = _user_label(user)
        user_id = user["user_id"]
        reason = html.escape(user["ban_reason"] or "без причины")
        lines.append(f"{i}. {html.escape(label)} — <code>{user_id}</code>")
        lines.append(f"    <i>{reason}</i>")
        buttons.append(InlineKeyboardButton(
            text=f"{i}. {label[:24]}", callback_data=f"banmedia:{user_id}",
        ))

    keyboard = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    if pages > 1:
        navigation = []
        if page > 0:
            navigation.append(InlineKeyboardButton(text="«", callback_data=f"banlist:{page - 1}"))
        navigation.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="banlist:noop"))
        if page + 1 < pages:
            navigation.append(InlineKeyboardButton(text="»", callback_data=f"banlist:{page + 1}"))
        keyboard.append(navigation)

    lines.extend(["", "Выбери пользователя, чтобы открыть вложение.", "Разблокировать: <code>/unban &lt;id&gt;</code>"])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=keyboard)


@router.message(Command("banlist"))
async def cmd_banlist(message: Message) -> None:
    """/banlist — список заблокированных и просмотр их вложений."""
    if not _is_admin(message.from_user.id):
        return

    text, keyboard = await _banlist_page(0)
    await message.answer(text, reply_markup=keyboard, parse_mode="HTML")


@router.callback_query(F.data.regexp(r"^banlist:(?:noop|[0-9]{1,9})$"))
async def cb_banlist(callback: CallbackQuery) -> None:
    await safe_answer(callback)
    if not _is_admin(callback.from_user.id) or not isinstance(callback.message, Message):
        return

    page = callback.data.split(":")[1]
    if page == "noop":
        return

    text, keyboard = await _banlist_page(int(page))
    try:
        await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


@router.callback_query(F.data.regexp(r"^banmedia:-?[0-9]{1,18}$"))
async def cb_ban_media(callback: CallbackQuery, bot: Bot) -> None:
    if not _is_admin(callback.from_user.id):
        await safe_answer(callback, "⛔ Нет доступа", show_alert=True)
        return
    if not isinstance(callback.message, Message) or callback.message.chat.type != "private":
        await safe_answer(callback, "Открой /banlist в личном чате с ботом.", show_alert=True)
        return

    user_id = int(callback.data.split(":")[1])
    user = await db.get_user(user_id)
    if not user or not user["banned"]:
        await safe_answer(callback, "Пользователь больше не заблокирован.", show_alert=True)
        return

    from handlers.dating import format_profile, is_invalid_profile_media, send_anketa_card

    media_field = {
        "photo": "dating_photo_id", "video": "dating_video_id", "circle": "video_note_id",
    }.get(user.get("ban_media_kind"))
    evidence_id = user.get("ban_media_id")
    reason = html.escape(user["ban_reason"] or user.get("reject_reason") or "без причины")
    details = f"ID <code>{user_id}</code>\nПричина бана: {reason}"

    if media_field and evidence_id:
        profile = {media_field: evidence_id}
        text = f"🔨 <b>Вложение, вызвавшее автобан</b>\n\n{details}"
    else:
        profile = dict(user)
        if not dating_db.has_profile_media(profile):
            profile["dating_photo_id"] = profile.get("photo_id")
        if not dating_db.has_profile_media(profile):
            await safe_answer(callback, "Вложение для этого бана не сохранилось.", show_alert=True)
            return
        text = format_profile(profile, header="🔨 <b>Сохранённая анкета</b>") + f"\n\n{details}"

    await safe_answer(callback)
    try:
        await send_anketa_card(bot, callback.message.chat.id, profile, text)
    except TelegramBadRequest as exc:
        if not is_invalid_profile_media(exc):
            raise
        await callback.message.answer("⚠️ Telegram больше не может открыть это вложение.")


# ==========================================================================
# ДИАГНОСТИКА БАЗЫ
# ==========================================================================

@router.message(Command("dbinfo"))
async def cmd_dbinfo(message: Message) -> None:
    """/dbinfo — с каким файлом базы работает этот процесс.

    Нужна, когда цифры «скачут»: если один и тот же бот отвечает разными
    значениями, значит запущено несколько копий с разными файлами базы.
    Команда показывает путь, размер и содержимое — по ним видно, какая
    именно копия ответила.
    """
    if not _is_admin(message.from_user.id):
        return

    path = config.db_path

    try:
        size = os.path.getsize(path)
        mtime = datetime.fromtimestamp(os.path.getmtime(path)).strftime(
            "%d.%m.%Y %H:%M:%S"
        )
    except OSError:
        size, mtime = 0, "—"

    counts = {}
    async with aiosqlite.connect(path) as conn:
        for table in ("users", "kruzhki", "dating_likes", "dating_matches"):
            try:
                cur = await conn.execute(f"SELECT COUNT(*) FROM {table}")
                row = await cur.fetchone()
                counts[table] = row[0] if row else 0
            except Exception:
                counts[table] = "—"

        try:
            cur = await conn.execute("SELECT MAX(kruzhok_id) FROM kruzhki")
            row = await cur.fetchone()
            last_id = row[0] if row and row[0] else "—"
        except Exception:
            last_id = "—"

        try:
            cur = await conn.execute("PRAGMA journal_mode")
            journal = (await cur.fetchone())[0]
        except Exception:
            journal = "—"

    await message.answer(
        "🗄 <b>База данных</b>\n\n"
        f"<code>{html.escape(path)}</code>\n\n"
        f"Размер: <b>{size // 1024} КБ</b>\n"
        f"Изменена: {mtime}\n"
        f"Журнал: {journal}\n"
        f"PID процесса: <code>{os.getpid()}</code>\n\n"
        f"👥 Пользователей: <b>{counts['users']}</b>\n"
        f"🎥 Кружков: <b>{counts['kruzhki']}</b> (последний #{last_id})\n"
        f"❤️ Лайков: <b>{counts['dating_likes']}</b>\n"
        f"🤝 Симпатий: <b>{counts['dating_matches']}</b>\n\n"
        "<i>Если при повторном вызове путь или PID меняются — "
        "запущено несколько копий бота.</i>",
        parse_mode="HTML",
    )


# ==========================================================================
# ЗАКРЕПЛЁННЫЕ ДЕМО-АНКЕТЫ ДЛЯ ЗНАКОМСТВА
# ==========================================================================

@router.message(Command("pinonboard"))
async def cmd_pin_onboard(message: Message) -> None:
    """/pinonboard <slot> <user_id> — закрепить анкету в витрину новичка.

    slot: 0 — первая показанная анкета, 1 — вторая.

    Снимок анкеты сохраняется в момент закрепления. Заблокированные
    пользователи исключаются из показа.
    """
    if not _is_admin(message.from_user.id):
        return

    parts = (message.text or "").split()
    if len(parts) != 3 or parts[1] not in {"0", "1"} or not parts[2].lstrip("-").isdigit():
        await message.answer(
            "<b>Закрепить анкету для знакомства новичка</b>\n\n"
            "<code>/pinonboard &lt;слот&gt; &lt;user_id&gt;</code>\n\n"
            "Слот 0 — первая анкета, 1 — вторая.\n\n"
            "Пример:\n<code>/pinonboard 0 7734949712</code>",
            parse_mode="HTML",
        )
        return

    slot, user_id = int(parts[1]), int(parts[2])
    ok = await dating_db.pin_onboarding_profile(slot, user_id)

    if not ok:
        await message.answer(
            f"⚠️ У пользователя <code>{user_id}</code> нет анкеты с фото, видео или кружком — "
            "закреплять нечего.",
            parse_mode="HTML",
        )
        return

    await message.answer(
        f"📌 Слот {slot} закреплён за анкетой <code>{user_id}</code>.\n\n"
        f"Новички увидят эту анкету после /start под номером {slot + 1}.",
        parse_mode="HTML",
    )


@router.message(Command("unpinonboard"))
async def cmd_unpin_onboard(message: Message) -> None:
    """/unpinonboard <slot> — снять закрепление."""
    if not _is_admin(message.from_user.id):
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Использование: /unpinonboard <слот>")
        return

    slot = int(parts[1])
    removed = await dating_db.unpin_onboarding_profile(slot)
    await message.answer(
        f"✅ Слот {slot} освобождён." if removed else f"В слоте {slot} ничего не было."
    )


@router.message(Command("onboardpins", "pinboard"))
async def cmd_onboard_pins(message: Message, bot: Bot) -> None:
    """Предпросмотр закреплений для первого /start."""
    if not _is_admin(message.from_user.id):
        return

    pins = await dating_db.get_start_pin_candidates()
    if not pins:
        await message.answer(
            "Для первого /start закреплений пока нет. "
            "Задай номера 1 и 2 в /circles или слоты 0 и 1 через /pinonboard."
        )
        return

    await message.answer("📌 <b>Закрепления для первого /start</b>", parse_mode="HTML")

    from handlers.dating import format_profile, is_invalid_profile_media, send_anketa_card

    shown_slots = set()
    for pin in pins:
        slot = pin["slot"]
        if slot in shown_slots:
            continue
        if "kruzhok_id" in pin:
            source = f"Кружок <code>#{pin['kruzhok_id']}</code> из /circles"
        else:
            source = (
                f"Анкета <code>{pin['source_user_id']}</code> закреплена через /pinonboard\n"
                f"Снять: <code>/unpinonboard {slot}</code>"
            )
        text = f"{format_profile(pin, header=f'Позиция {slot + 1}')}\n\n{source}"
        try:
            await send_anketa_card(bot, message.chat.id, pin, text)
        except TelegramBadRequest as exc:
            if not is_invalid_profile_media(exc):
                raise
            await message.answer(f"Вложение для позиции {slot + 1} не открывается.", parse_mode="HTML")
        else:
            shown_slots.add(slot)
