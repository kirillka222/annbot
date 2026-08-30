import time
import re
from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

import db
from config import config
from keyboards import MAIN_MENU, UPLOAD_MENU
from states import UploadStates
from validators import (
    has_forbidden_words,
    has_links_or_mentions,
    is_russian_only,
    validate_text,
)

router = Router(name="profile")


def get_premium_emoji(emoji_id: str, fallback: str = "•") -> str:
    """Возвращает HTML-тег для премиум эмодзи по ID."""
    if emoji_id and emoji_id.isdigit():
        return f'<tg-emoji emoji-id="{emoji_id}">🟣</tg-emoji>'
    return fallback


def _get_emoji_html(emoji_id: str, fallback: str = "•") -> str:
    """Возвращает HTML-тег для премиум эмодзи по его ID."""
    if emoji_id and emoji_id.isdigit():
        return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'
    return fallback


# Проверки текста живут в validators.py (общие для профиля и анкеты знакомств)


# ---------- ПРОФИЛЬ ----------

@router.message(F.text == "Профиль")
@router.message(Command("profile"))
async def show_profile(message: Message, bot: Bot) -> None:
    user = await db.get_or_create_user(message.from_user.id, message.from_user.username)
    refs = await db.referral_count(message.from_user.id)
    kruzhki_count = await db.kruzhok_count_for_owner(message.from_user.id)
    balance = await db.get_balance(message.from_user.id)

    likes, dislikes = await db.get_user_likes_dislikes(message.from_user.id)
    views = await db.kruzhok_views_count(message.from_user.id)
    author_views = await db.get_author_views_count(message.from_user.id)

    username = message.from_user.username or "no_username"
    first_name = message.from_user.first_name or "Пользователь"

    me = await bot.get_me()
    ref_link = f"https://t.me/{me.username}?start={message.from_user.id}"

    # Эмодзи для профиля
    emoji_profile = _get_emoji_html(getattr(config, 'icon_emoji_profile', ''), "📋")
    emoji_user = _get_emoji_html(getattr(config, 'icon_emoji_user', ''), "👤")
    emoji_upload = _get_emoji_html(getattr(config, 'icon_emoji_upload', ''), "📹")
    emoji_like = _get_emoji_html(getattr(config, 'icon_emoji_like', ''), "❤️")
    emoji_dislike = _get_emoji_html(getattr(config, 'icon_emoji_dislike', ''), "👎")
    emoji_balance = _get_emoji_html(getattr(config, 'icon_emoji_balance', ''), "💳")
    emoji_author_views = _get_emoji_html(getattr(config, 'icon_emoji_author_views', ''), "🔍")
    emoji_circle_views = _get_emoji_html(getattr(config, 'icon_emoji_circle_views', ''), "👀")
    emoji_friends = _get_emoji_html(getattr(config, 'icon_emoji_friends', ''), "🤝")
    emoji_link = _get_emoji_html(getattr(config, 'icon_emoji_link', ''), "🔗")

    # Статистика знакомств вместо прежних кружков и монет
    import dating_db

    anketa_likes = await dating_db.likes_received_count(message.from_user.id)
    anketa_matches = await dating_db.matches_count(message.from_user.id)
    anketa_viewed = await dating_db.profiles_viewed_count(message.from_user.id)

    emoji_name = _get_emoji_html(
        getattr(config, "icon_profile_name", "") or getattr(config, "icon_emoji_user", ""),
        "👤",
    )
    emoji_viewed = _get_emoji_html(getattr(config, "icon_viewed", ""), "👁")
    emoji_matches = _get_emoji_html(getattr(config, "icon_matches", ""), "🤝")

    profile_text = (
        f"{emoji_profile} <b>Твой профиль</b>\n\n"
        f"{emoji_name} <b>{first_name}</b> (@{username})\n\n"
        f"{emoji_like} Лайков получено: <b>{anketa_likes}</b>\n"
        f"{emoji_matches} Взаимных симпатий: <b>{anketa_matches}</b>\n\n"
        f"Статистика\n"
        f"{emoji_viewed} Просмотрено анкет: <b>{anketa_viewed}</b>\n"
        f"{emoji_friends} Приглашено друзей: <b>{refs}</b>\n\n"
        f"{emoji_link} <b>Твоя реферальная ссылка:</b>\n"
        f"<code>{ref_link}</code>\n"
    )

    # Кнопки
    my_circles_btn = InlineKeyboardButton(
        text="Мои кружки",
        callback_data="my_circles_page_0"
    )
    my_circles_emoji = getattr(config, 'icon_emoji_my_circles', '')
    if my_circles_emoji:
        my_circles_btn.icon_custom_emoji_id = my_circles_emoji

    # КНОПКА "МОЯ АНКЕТА" - ЗАКОММЕНТИРОВАНА
    # my_anketa_btn = InlineKeyboardButton(
    #     text="Моя анкета",
    #     callback_data="show_my_anketa"
    # )
    # my_anketa_emoji = getattr(config, 'icon_emoji_my_anketa', '')
    # if my_anketa_emoji:
    #     my_anketa_btn.icon_custom_emoji_id = my_anketa_emoji

    buy_views_btn = InlineKeyboardButton(
        text="Купить просмотры",
        callback_data="buy_views"
    )
    buy_views_btn.style = "success"
    buy_views_emoji = getattr(config, 'icon_emoji_buy_views', '')
    if buy_views_emoji:
        buy_views_btn.icon_custom_emoji_id = buy_views_emoji

    back_menu_btn = InlineKeyboardButton(
        text="« Назад в меню",
        callback_data="back_to_menu"
    )

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [my_circles_btn],
            # [my_anketa_btn],  # ЗАКОММЕНТИРОВАНО
            [buy_views_btn],
            [back_menu_btn]
        ]
    )

    await message.answer(
        profile_text,
        reply_markup=keyboard,
        parse_mode="HTML"
    )


# Анкета переехала в handlers/dating.py (режим знакомств с кружком)


# ---------- МОИ КРУЖКИ ----------

@router.callback_query(F.data.startswith("my_circles_page_"))
async def show_my_circles(callback: CallbackQuery, bot: Bot) -> None:
    page = int(callback.data.split("_")[-1])
    user_id = callback.from_user.id
    limit = 5
    offset = page * limit

    circles = await db.get_user_kruzhki_with_stats(user_id, limit, offset)
    total = await db.get_user_kruzhki_count(user_id)
    total_pages = (total + limit - 1) // limit if total > 0 else 1

    if not circles:
        try:
            await callback.message.edit_text(
                "📭 У вас пока нет загруженных кружков.\n\n"
                "Запиши свой первый кружок через меню «Загрузить»!",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="« Назад в профиль", callback_data="back_to_profile")]
                    ]
                )
            )
        except Exception:
            await callback.message.delete()
            await callback.message.answer(
                "📭 У вас пока нет загруженных кружков.\n\n"
                "Запиши свой первый кружок через меню «Загрузить»!",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="« Назад в профиль", callback_data="back_to_profile")]
                    ]
                )
            )
        await callback.answer()
        return

    try:
        await callback.message.delete()
    except Exception:
        pass

    # ===== ВСЕ ЭМОДЗИ ДЛЯ КРУЖКОВ БЕРУТСЯ ИЗ КОНФИГА =====
    emoji_video = _get_emoji_html(getattr(config, 'icon_emoji_circle_video', ''), "📹")
    emoji_like = _get_emoji_html(getattr(config, 'icon_emoji_like', ''), "❤️")
    emoji_dislike = _get_emoji_html(getattr(config, 'icon_emoji_dislike', ''), "👎")
    emoji_calendar = _get_emoji_html(getattr(config, 'icon_emoji_calendar', ''), "📅")
    emoji_delete = _get_emoji_html(getattr(config, 'icon_emoji_delete', ''), "🗑")
    emoji_circles_title = _get_emoji_html(getattr(config, 'icon_emoji_my_circles', ''), "📹")
    emoji_back = _get_emoji_html(getattr(config, 'icon_emoji_back', ''), "«")

    for circle in circles:
        created = time.strftime("%d.%m.%Y %H:%M", time.localtime(circle['created_at']))

        try:
            await bot.send_video_note(
                callback.message.chat.id,
                circle['video_id']
            )
        except Exception:
            # Мёртвый file_id (например, база с другого токена) - убираем запись
            await db.delete_kruzhok(circle['kruzhok_id'], user_id)
            continue

        caption = (
            f"{emoji_video} <b>Кружок #{circle['kruzhok_id']}</b>\n"
            f"{emoji_like} {circle['likes']}  {emoji_dislike} {circle['dislikes']}\n"
            f"{emoji_calendar} {created}"
        )

        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(
                    text=f"{emoji_delete} Удалить кружок #{circle['kruzhok_id']}",
                    callback_data=f"delete_circle_{circle['kruzhok_id']}"
                )]
            ]
        )

        await bot.send_message(
            callback.message.chat.id,
            caption,
            reply_markup=keyboard,
            parse_mode="HTML"
        )

    nav_buttons = []
    nav_buttons.append(InlineKeyboardButton(
        text=f"{emoji_back} Назад в профиль",
        callback_data="back_to_profile"
    ))

    pagination = []
    if page > 0:
        pagination.append(InlineKeyboardButton(
            text="⬅️ Назад",
            callback_data=f"my_circles_page_{page - 1}"
        ))
    if page < total_pages - 1 and len(circles) == limit:
        pagination.append(InlineKeyboardButton(
            text="Вперед ➡️",
            callback_data=f"my_circles_page_{page + 1}"
        ))

    if pagination:
        nav_buttons = pagination + nav_buttons

    keyboard_rows = []
    for i in range(0, len(nav_buttons), 2):
        keyboard_rows.append(nav_buttons[i:i + 2])

    await bot.send_message(
        callback.message.chat.id,
        f"{emoji_circles_title} <b>Мои кружки</b> (всего: {total}) — страница {page + 1} из {total_pages}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard_rows),
        parse_mode="HTML"
    )

    await callback.answer()


@router.callback_query(F.data.startswith("delete_circle_"))
async def delete_circle(callback: CallbackQuery) -> None:
    kruzhok_id = int(callback.data.split("_")[-1])
    user_id = callback.from_user.id

    success = await db.delete_kruzhok(kruzhok_id, user_id)

    if success:
        await callback.answer("✅ Кружок удален!", show_alert=True)
        await show_my_circles(callback, callback.bot)
    else:
        await callback.answer("❌ Не удалось удалить кружок", show_alert=True)


# ---------- КУПИТЬ ПРОСМОТРЫ ----------

@router.callback_query(F.data == "buy_views")
async def buy_views(callback: CallbackQuery) -> None:
    await callback.answer()

    emoji_buy_views = _get_emoji_html(getattr(config, 'icon_emoji_buy_views', ''), "⭐")

    text = (
        f"{emoji_buy_views} <b>Купить просмотры</b>\n\n"
        f"Купи просмотры для своих кружков!\n\n"
        f"📦 <b>Пакеты просмотров:</b>\n"
        f"1️⃣ 10 просмотров — 5 монет\n"
        f"2️⃣ 50 просмотров — 20 монет\n"
        f"3️⃣ 100 просмотров — 35 монет\n\n"
        f"Выбери пакет:"
    )

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="10 просмотров (5💰)", callback_data="buy_views_10"),
                InlineKeyboardButton(text="50 просмотров (20💰)", callback_data="buy_views_50"),
            ],
            [
                InlineKeyboardButton(text="100 просмотров (35💰)", callback_data="buy_views_100"),
            ],
            [
                InlineKeyboardButton(text="« Назад в профиль", callback_data="back_to_profile")
            ]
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


@router.callback_query(F.data.startswith("buy_views_"))
async def buy_views_pack(callback: CallbackQuery, bot: Bot) -> None:
    user_id = callback.from_user.id
    pack = int(callback.data.split("_")[2])

    prices = {
        10: 5,
        50: 20,
        100: 35
    }

    cost = prices.get(pack, 0)
    if cost == 0:
        await callback.answer("❌ Неверный пакет", show_alert=True)
        return

    balance = await db.get_balance(user_id)
    if balance < cost:
        await callback.answer(
            f"❌ Недостаточно монет! Нужно {cost} монет.\n"
            f"💰 Твой баланс: {balance}",
            show_alert=True
        )
        return

    if not await db.try_charge(user_id, cost):
        await callback.answer("❌ Ошибка списания монет!", show_alert=True)
        return

    await db.add_user_views(user_id, pack)

    await callback.answer(
        f"✅ Куплено {pack} просмотров за {cost} монет!",
        show_alert=True
    )

    await back_to_profile(callback, bot)


# ---------- НАВИГАЦИЯ ----------

@router.callback_query(F.data == "back_to_profile")
async def back_to_profile(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()

    try:
        await callback.message.delete()
    except Exception:
        pass

    user = await db.get_or_create_user(callback.from_user.id, callback.from_user.username)
    refs = await db.referral_count(callback.from_user.id)
    kruzhki_count = await db.kruzhok_count_for_owner(callback.from_user.id)
    balance = await db.get_balance(callback.from_user.id)

    likes, dislikes = await db.get_user_likes_dislikes(callback.from_user.id)
    views = await db.kruzhok_views_count(callback.from_user.id)
    author_views = await db.get_author_views_count(callback.from_user.id)

    username = callback.from_user.username or "no_username"
    first_name = callback.from_user.first_name or "Пользователь"

    me = await bot.get_me()
    ref_link = f"https://t.me/{me.username}?start={callback.from_user.id}"

    emoji_profile = _get_emoji_html(getattr(config, 'icon_emoji_profile', ''), "📋")
    emoji_user = _get_emoji_html(getattr(config, 'icon_emoji_user', ''), "👤")
    emoji_upload = _get_emoji_html(getattr(config, 'icon_emoji_upload', ''), "📹")
    emoji_like = _get_emoji_html(getattr(config, 'icon_emoji_like', ''), "❤️")
    emoji_dislike = _get_emoji_html(getattr(config, 'icon_emoji_dislike', ''), "👎")
    emoji_balance = _get_emoji_html(getattr(config, 'icon_emoji_balance', ''), "💳")
    emoji_author_views = _get_emoji_html(getattr(config, 'icon_emoji_author_views', ''), "🔍")
    emoji_circle_views = _get_emoji_html(getattr(config, 'icon_emoji_circle_views', ''), "👀")
    emoji_friends = _get_emoji_html(getattr(config, 'icon_emoji_friends', ''), "🤝")
    emoji_link = _get_emoji_html(getattr(config, 'icon_emoji_link', ''), "🔗")

    profile_text = (
        f"{emoji_profile} <b>Твой профиль</b>\n\n"
        f"{emoji_user} <b>{first_name}</b> (@{username})\n\n"
        f"{emoji_upload} Загружено всего: <b>{kruzhki_count}</b>\n"
        f"{emoji_like} Лайков: <b>{likes}</b> · {emoji_dislike} Дизлайков: <b>{dislikes}</b>\n"
        f"{emoji_balance} Баланс: <b>{balance}</b>\n\n"
        f"Статистика\n"
        f"{emoji_author_views} Просмотров авторов: <b>{author_views}</b>\n"
        f"{emoji_circle_views} Просмотров кружков: <b>{views}</b>\n"
        f"{emoji_friends} Приглашено друзей: <b>{refs}</b>\n\n"
        f"{emoji_link} <b>Твоя реферальная ссылка:</b>\n"
        f"<code>{ref_link}</code>\n"
    )

    my_circles_btn = InlineKeyboardButton(
        text="Мои кружки",
        callback_data="my_circles_page_0"
    )
    my_circles_emoji = getattr(config, 'icon_emoji_my_circles', '')
    if my_circles_emoji:
        my_circles_btn.icon_custom_emoji_id = my_circles_emoji

    # КНОПКА "МОЯ АНКЕТА" - ЗАКОММЕНТИРОВАНА
    # my_anketa_btn = InlineKeyboardButton(
    #     text="Моя анкета",
    #     callback_data="show_my_anketa"
    # )
    # my_anketa_emoji = getattr(config, 'icon_emoji_my_anketa', '')
    # if my_anketa_emoji:
    #     my_anketa_btn.icon_custom_emoji_id = my_anketa_emoji

    buy_views_btn = InlineKeyboardButton(
        text="Купить просмотры",
        callback_data="buy_views"
    )
    buy_views_btn.style = "success"
    buy_views_emoji = getattr(config, 'icon_emoji_buy_views', '')
    if buy_views_emoji:
        buy_views_btn.icon_custom_emoji_id = buy_views_emoji

    back_menu_btn = InlineKeyboardButton(
        text="» Назад в меню",
        callback_data="back_to_menu"
    )

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [my_circles_btn],
            # [my_anketa_btn],  # ЗАКОММЕНТИРОВАНО
            [buy_views_btn],
            [back_menu_btn]
        ]
    )

    await bot.send_message(
        callback.message.chat.id,
        profile_text,
        reply_markup=keyboard,
        parse_mode="HTML"
    )


@router.callback_query(F.data == "back_to_menu")
async def back_to_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.message.answer("Главное меню:", reply_markup=MAIN_MENU)


# ---------- ЗАГРУЗКА ДОПОЛНИТЕЛЬНОГО КРУЖКА ----------
# Создание анкеты и запись основного кружка живут в handlers/dating.py.
# Здесь остаётся только загрузка дополнительных кружков в старую ленту.

@router.message(Command("upload"))
async def upload_menu(message: Message, state: FSMContext) -> None:
    await state.set_state(UploadStates.waiting_video)
    await message.answer(
        "📹 Пришли кружок (видео-заметку) — он добавится в ленту кружков.",
        reply_markup=UPLOAD_MENU,
    )


async def start_upload_video(message: Message, state: FSMContext) -> None:
    """Оставлено для обратной совместимости со старыми вызовами."""
    await state.set_state(UploadStates.waiting_video)
    await message.answer("📹 Запиши и отправь кружок (видео-заметку).")


@router.message(UploadStates.waiting_video, F.video_note)
async def process_video(message: Message, state: FSMContext) -> None:
    await db.add_kruzhok(message.from_user.id, message.video_note.file_id)
    await state.clear()
    await message.answer("✅ Кружок сохранён!", reply_markup=MAIN_MENU)


@router.message(UploadStates.waiting_video)
async def process_video_wrong_type(message: Message) -> None:
    await message.answer(
        "Нужен именно кружок (видео-заметка) — зажми кнопку камеры в Telegram "
        "и запиши круглое видео."
    )