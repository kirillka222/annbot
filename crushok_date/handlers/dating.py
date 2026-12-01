"""Анкеты с фото, видео или кружком, лента и симпатии."""

import asyncio
import html
import logging
import random
import re
import time
from urllib.parse import quote

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, StateFilter, Filter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
    User,
)

import dating_db
import db
import economy
import maintenance
import nsfw_check
import video_notes
from config import config
from keyboards import (
    BTN_TOP,
    BTN_BACK,
    BTN_CONFIRM_REDO,
    BTN_CONFIRM_MEDIA_REDO,
    BTN_CONFIRM_MEDIA_REDO_LEGACY,
    BTN_CONFIRM_VIDEO_REDO,
    BTN_CONFIRM_YES,
    BTN_DISLIKE,
    BTN_EDIT_ANKETA,
    BTN_FEMALE,
    BTN_HIDE,
    BTN_LIKE,
    BTN_LOOK_ANY,
    BTN_LOOK_FEMALE,
    BTN_LOOK_MALE,
    BTN_MALE,
    BTN_MATCHES,
    BTN_INCOMING,
    BTN_MY_ANKETA,
    BTN_NEW_CIRCLE,
    BTN_NEW_MEDIA,
    BTN_REPORT,
    BTN_SEARCH,
    BTN_SHOW,
    BTN_SKIP,
    BTN_SLEEP,
    BTN_SLEEP_SHORT,
    CONFIRM_MENU,
    GENDER_MENU,
    LOOKING_FOR_MENU,
    MAIN_MENU,
    MY_ANKETA_MENU,
    RECORD_MENU,
    SKIP_MENU,
    SLEEP_MENU,
)
from profile_visibility import track_card
from states import AnketaStates, BrowseStates, EditStates
from validators import (
    BIO_WITH_LINKS_LIMIT, bio_link_url, has_letters, is_letters_only, split_bio_links,
    validate_profile_bio, validate_text,
)

logger = logging.getLogger(__name__)
router = Router(name="dating")
admin_commands = Router(name="dating_admin_commands")


class NotCommand(Filter):
    async def __call__(self, message: Message) -> bool:
        return not (message.text or "").startswith("/")



# ==========================================================================
# ВСПОМОГАТЕЛЬНОЕ
# ==========================================================================

# Тексты кнопок меню. В ленте они НЕ должны восприниматься как сообщение
# к лайку — иначе нажатие «Моя анкета» улетит другому пользователю.
MENU_TEXTS = {
    BTN_SEARCH, BTN_MY_ANKETA, BTN_MATCHES, BTN_INCOMING, BTN_SLEEP, BTN_BACK, BTN_SHOW,
    "Мои симпатии",
    BTN_HIDE, BTN_EDIT_ANKETA, BTN_NEW_CIRCLE, BTN_NEW_MEDIA, BTN_CONFIRM_YES,
    BTN_CONFIRM_REDO, BTN_CONFIRM_VIDEO_REDO, BTN_CONFIRM_MEDIA_REDO, BTN_CONFIRM_MEDIA_REDO_LEGACY, BTN_SKIP,
    # Старые подписи с эмодзи: у кого-то могла остаться прежняя клавиатура
    "🎯 Задания", "Задания", "🛒 Магазин", "Магазин", "⭐ Премиум", "Премиум",
    "1️⃣ Смотреть анкеты", "2️⃣ Моя анкета", "3️⃣ Мои симпатии", "4️⃣ Отдохнуть",
    BTN_TOP, "Отдохнуть", "Битва кружков",
    "✏️ Изменить анкету", "🎥 Перезаписать кружок", "🙈 Скрыть анкету",
    "Профиль", "🎥 Смотреть кружки",
    "Назад в меню", "⬅️ Назад в меню", "» Назад в меню",
}

GENDER_MAP = {BTN_MALE: "male", BTN_FEMALE: "female"}
LOOKING_MAP = {
    BTN_LOOK_MALE: "male",
    BTN_LOOK_FEMALE: "female",
    BTN_LOOK_ANY: "any",
}

GENDER_EMOJI = {"male": "👨", "female": "👩"}
LOOKING_TEXT = {"male": "парней", "female": "девушек", "any": "всех"}


def esc(text: str | None) -> str:
    """Экранирует пользовательский текст для parse_mode=HTML."""
    return html.escape(str(text)) if text else ""


# ID, которые Telegram отверг. Премиум-эмодзи — это документ на серверах
# Telegram; если ID не существует или недоступен боту, приходит ошибка
# DOCUMENT_INVALID и ПАДАЕТ ВСЁ СООБЩЕНИЕ. Чтобы один неверный ID в .env
# не ломал целый экран, такие ID запоминаются и дальше не используются —
# на их месте показывается обычный эмодзи.
BROKEN_EMOJI: set[str] = set()


def pe(emoji_id: str, fallback: str) -> str:
    """Премиум-эмодзи по ID, с обычным эмодзи как запасным вариантом.

    Если ID не задан в .env или Telegram его уже отверг, вернётся обычный
    эмодзи — интерфейс не поедет.
    """
    emoji_id = str(emoji_id or "")
    if emoji_id.isdigit() and emoji_id not in BROKEN_EMOJI:
        return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'
    return fallback


def strip_premium_emoji(text: str) -> str:
    """Убирает премиум-эмодзи, оставляя обычные символы внутри тегов."""
    return re.sub(r'<tg-emoji emoji-id="\d+">(.*?)</tg-emoji>', r"\1", text)


async def validate_premium_emoji(bot: Bot) -> list[str]:
    """Проверяет все ID премиум-эмодзи из настроек одним запросом.

    Telegram возвращает только существующие эмодзи, остальные молча
    пропускает — их и помечаем нерабочими. Делать это на старте важно:
    один неверный ID роняет ВСЁ сообщение с ошибкой DOCUMENT_INVALID,
    а так он просто заменится обычным эмодзи.
    """
    ids = sorted({
        str(value) for name, value in vars(config).items()
        if name.startswith("icon") and str(value).isdigit()
    })
    if not ids:
        return []

    broken: list[str] = []

    # За раз можно спросить не больше 200
    for chunk in (ids[i:i + 200] for i in range(0, len(ids), 200)):
        try:
            found = await bot.get_custom_emoji_stickers(chunk)
        except Exception as e:
            logger.warning("Не удалось проверить премиум-эмодзи: %s", e)
            return []

        alive = {sticker.custom_emoji_id for sticker in found}
        broken += [emoji_id for emoji_id in chunk if emoji_id not in alive]

    if broken:
        BROKEN_EMOJI.update(broken)
        logger.error(
            "Telegram не знает эти ID премиум-эмодзи, будут обычные: %s",
            ", ".join(broken),
        )
    else:
        logger.info("Премиум-эмодзи проверены: все %s ID рабочие", len(ids))

    return broken


async def send_html(
    bot: Bot, chat_id: int, text: str, *, photo: str | None = None, video: str | None = None, **kwargs
):
    """Отправляет HTML-сообщение или медиа с подписью.

    Если Telegram ответил DOCUMENT_INVALID, ID из сообщения помечаются
    нерабочими и письмо уходит повторно с обычными эмодзи. В лог попадают
    сами ID — по ним видно, что чинить в .env.
    """
    kwargs.setdefault("parse_mode", "HTML")

    if photo or video:
        plain = html.unescape(re.sub(r"<[^>]+>", "", text)).encode("utf-16-le")
        if len(plain) > 2048:
            text = plain[:2046].decode("utf-16-le", errors="ignore") + "…"
            kwargs["parse_mode"] = None

    async def send(content: str) -> Message:
        if photo:
            return await bot.send_photo(chat_id, photo, caption=content, **kwargs)
        if video:
            return await bot.send_video(chat_id, video, caption=content, **kwargs)
        return await bot.send_message(chat_id, content, **kwargs)

    try:
        return await send(text)
    except TelegramBadRequest as e:
        if "DOCUMENT_INVALID" not in str(e) and "EMOJI" not in str(e).upper():
            raise

        # Какой именно ID виноват, из ответа не видно, поэтому здесь
        # ничего не блокируем — иначе из-за одного плохого ID пропали бы
        # все премиум-эмодзи экрана. Список нерабочих формирует
        # validate_premium_emoji() на старте бота.
        ids = re.findall(r'<tg-emoji emoji-id="(\d+)"', text)
        logger.error(
            "Telegram отверг сообщение с премиум-эмодзи %s — отправляю "
            "с обычными. Проверьте эти ID в .env.", ids,
        )
        return await send(strip_premium_emoji(text))


async def _send_anketa_description(bot: Bot, chat_id: int, profile: dict, text: str, reply_markup) -> Message:
    if profile.get("dating_photo_id"):
        return await send_html(bot, chat_id, text, photo=profile["dating_photo_id"], reply_markup=reply_markup)
    if profile.get("dating_video_id"):
        return await send_html(bot, chat_id, text, video=profile["dating_video_id"], reply_markup=reply_markup)
    return await send_html(bot, chat_id, text, reply_markup=reply_markup, link_preview_options=NO_PREVIEW)


async def send_anketa_card(
    bot: Bot, chat_id: int, profile: dict, text: str, reply_markup=None,
    *, circle_markup=None, public: bool = False,
) -> Message | None:
    """Отправляет фото или видео с подписью, а кружок с отдельным описанием."""
    profile_id = profile.get("source_user_id", profile.get("user_id"))
    messages = []
    if profile.get("video_note_id"):
        messages.append(await video_notes.send_circle(
            bot, chat_id, profile["video_note_id"], reply_markup=circle_markup,
        ))
    try:
        card = await _send_anketa_description(bot, chat_id, profile, text, reply_markup)
    except TelegramAPIError:
        if public and messages:
            await track_card(bot, profile_id, chat_id, *messages)
        raise
    messages.append(card)
    if public and not await track_card(bot, profile_id, chat_id, *messages):
        return None
    return card


def is_invalid_profile_media(exc: Exception) -> bool:
    return isinstance(exc, TelegramBadRequest) and any(token in str(exc).lower() for token in (
        "wrong file identifier", "wrong remote file identifier", "file_id invalid",
        "file reference expired", "wrong file type", "type of file mismatch",
    ))


class _CardHeader:
    """Заголовок карточки: премиум-эмодзи + «Кружок от пользователя».

    Собирается в момент обращения, а не при импорте: так значение берётся
    из уже загруженного .env, а не из пустого конфига.
    """

    def __str__(self) -> str:
        return f'{pe(config.icon_video, "🎥")} <b>Кружок от пользователя</b>'


CARD_HEADER = _CardHeader()


def gender_emoji(gender: str | None) -> str:
    """Эмодзи пола, выбранного при заполнении анкеты.

    ID берутся из .env (ICON_EMOJI_GENDER_MALE / ICON_EMOJI_GENDER_FEMALE);
    если они не заданы, подставляются обычные 👨 / 👩. Используется и в
    ленте, и на экране «Твоя анкета» — эмодзи везде одинаковые.
    """
    if gender == "male":
        return pe(config.icon_gender_male, "👨")
    if gender == "female":
        return pe(config.icon_gender_female, "👩")
    return "👤"


# Ссылки в анкетах не должны разворачиваться в карточку предпросмотра:
# имя-ссылка нужно только чтобы открыть чат, а превью занимает пол-экрана
# и показывает чужую аватарку вместо кружка.
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


# Горизонтальная линия между блоками — как на экране «Твой профиль»
DIVIDER = "━━━━━━━━━━━━━━━━"

# Отступ описания, чтобы оно начиналось под словом «Описание», а не с края.
# Именно неразрывные пробелы: обычные Telegram схлопывает в один.
BIO_INDENT = "\u00a0" * 4


def hide(text: str) -> str:
    """Прячет текст под спойлер — открывается по нажатию."""
    return f"<tg-spoiler>{text}</tg-spoiler>" if text else ""


def profile_link(profile: dict) -> str | None:
    """Ссылка на профиль автора анкеты.

    По @username надёжнее: ссылка tg://user?id= открывается не во всех
    клиентах и не для всех пользователей, поэтому она запасной вариант.
    """
    if profile.get("managed") or (profile.get("user_id") or 0) < 0:
        return None
    username = profile.get("username")
    if username:
        return f"https://t.me/{username}"
    if profile.get("user_id"):
        return f"tg://user?id={profile['user_id']}"
    return None


def format_profile(
    profile: dict,
    header: str | None = None,
    spoiler: bool = False,
    show_badge: bool = True,
    with_link: bool = False,
) -> str:
    """Собирает текст карточки анкеты.

    Вид в ленте:

        🎥 Кружок от пользователя      <- премиум-эмодзи + жирный заголовок

        👨 Имя, 18                     <- эмодзи пола, имя и возраст

        описание

    spoiler          — больше не используется, оставлен для совместимости.
    header           — свой заголовок вместо стандартного.
    show_badge=False — без метки PREMIUM у имени. Нужно на экране «Моя
                       анкета», где про подписку есть отдельная строка:
                       иначе премиум-эмодзи задвоится.
    with_link=True   — имя становится ссылкой на пользователя. Включается
                       только для премиум-зрителей: это и есть привилегия
                       «написать не дожидаясь взаимной симпатии».
    """
    emoji = gender_emoji(profile.get("gender"))

    # Значок премиума виден прямо в карточке
    is_premium = (profile.get("premium_until") or 0) > int(time.time())
    badge = (
        " " + pe(config.icon_emoji_buy_views, "⭐") + " <b>PREMIUM</b>"
        if is_premium and show_badge
        else ""
    )

    name = esc(profile.get("name") or "Без имени")
    age = profile.get("age") or "?"
    bio = format_profile_bio(profile)

    # Премиум видит имя ссылкой и может написать первым
    if with_link:
        link = profile_link(profile)
        if link:
            name = f'<a href="{link}">{name}</a>'

    if profile.get("dating_video_id"):
        default_header = f'{pe(config.icon_video, "🎥")} <b>Видео пользователя</b>'
    elif profile.get("dating_photo_id"):
        default_header = f'{pe(config.icon_video, "🎥")} <b>Фото пользователя</b>'
    else:
        default_header = str(CARD_HEADER)
    lines = [header or default_header, ""]

    # Спойлеров больше нет: имя и описание видны сразу — так карточку
    # читают, не нажимая. Параметр spoiler оставлен для совместимости.
    lines.append(f"{emoji} <b>{name}</b>, {age}{badge}")
    if bio:
        lines.append("")
        lines.append(bio)

    return "\n".join(lines)


def format_profile_bio(profile: dict) -> str:
    parts = split_bio_links(profile.get("bio") or "")
    if (profile.get("premium_until") or 0) <= int(time.time()):
        return esc("".join(parts[::2]).strip())

    rendered = [esc(part) for part in parts]
    for index in range(1, len(parts), 2):
        url = bio_link_url(parts[index])
        if url:
            rendered[index] = f'<a href="{esc(url)}">{rendered[index]}</a>'
    return "".join(rendered).strip()


def contact_link(profile: dict) -> str:
    """Ссылка на пользователя: по @username, иначе по внутреннему ID."""
    username = profile.get("username")
    name = esc(profile.get("name") or "пользователь")
    if not profile_link(profile):
        return name
    if username:
        return f'<a href="https://t.me/{username}">@{username}</a>'
    return f'<a href="tg://user?id={profile["user_id"]}">{name}</a>'


async def _gate_blocked(message: Message, bot: Bot) -> bool:
    """Прогоняет обязательную подписку перед показом ленты.

    Логика ОП живёт в handlers/browse.py и переиспользуется как есть.
    Импорт локальный, чтобы не ловить циклические зависимости.
    Если что-то пошло не так — пользователя не блокируем (fail-open).
    """
    if not getattr(config, "dating_force_sub", True):
        return False

    # Премиум-привилегия: без обязательных подписок
    if await economy.is_premium(message.from_user.id):
        return False

    try:
        from handlers.browse import ensure_subscription

        return await ensure_subscription(
            message.from_user.id, bot, message.chat.id, user=message.from_user
        )
    except Exception as e:
        logger.warning("Проверка подписки пропущена из-за ошибки: %s", e)
        return False


async def require_profile(message: Message, state: FSMContext) -> dict | None:
    """Возвращает анкету пользователя или запускает мастер её создания."""
    profile = await dating_db.get_profile(message.from_user.id)
    if profile and profile.get("anketa_done") and dating_db.has_profile_media(profile):
        return profile

    await start_anketa_wizard(message, state)
    return None


# ==========================================================================
# СТАРТ / МАСТЕР АНКЕТЫ
# ==========================================================================

def wizard_intro() -> str:
    """Приветствие мастера анкеты.

    Собирается при вызове, а не при импорте: иначе премиум-эмодзи считался
    бы из ещё не загруженного .env и молча пропал.
    """
    return (
        f"{pe(config.icon_wizard, '📝')} <b>Давай создадим твою анкету</b>\n\n"
        "В анкету можно добавить <b>фото, видео или кружок</b>.\n\n"
        "Как тебя зовут?"
    )


async def start_anketa_wizard(
    message: Message, state: FSMContext, user=None, *,
    managed: bool = False, managed_id: int | None = None,
) -> None:
    """Первый шаг мастера: имя.

    user передаётся, когда мастер запущен кнопкой: у callback.message
    автор — сам бот, и без этого анкета завелась бы на него.
    """
    author = user or message.from_user
    if managed and (author.id not in config.admin_ids or message.chat.type != "private"):
        return
    if not managed:
        await db.get_or_create_user(author.id, author.username)
    await state.clear()
    if managed:
        await state.update_data(managed=True, managed_id=managed_id)
    await state.set_state(AnketaStates.waiting_name)
    await message.answer(
        "🎭 Укажи ник для анкеты бота. Он будет отображаться обычным текстом."
        if managed else wizard_intro(),
        reply_markup=RECORD_MENU,
        parse_mode="HTML",
    )


# ==========================================================================
# ЗНАКОМСТВО С БОТОМ (демо-анкеты для новичка)
# ==========================================================================
#
# Новичок видит два примера анкет с кнопками ленты перед созданием своей.

ONBOARDING_CTA = (
    "💌 Чтобы смотреть анкеты и ставить реакции, нужна своя анкета.\n"
    "Добавь имя, возраст и фото, видео или кружок."
)


def onboarding_kb() -> InlineKeyboardMarkup:
    """Кнопки под демо-анкетой — как в ленте.

    Кнопки «Далее» нет: обе анкеты приходят сами, одна за другой.
    Любая оценка ведёт к предложению создать свою анкету.
    """
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            _icon_btn("❤️", "onb:cta", config.icon_like),
            _icon_btn("👎", "onb:cta", config.icon_dislike),
        ],
        [_icon_btn("💬", "onb:cta", config.icon_message)],
    ])


def _onboarding_file(profile: dict) -> str | None:
    return profile.get("video_note_id") or profile.get("dating_photo_id") or profile.get("dating_video_id")


async def _show_onboarding_candidate(
    bot: Bot, chat_id: int, candidates: list[dict], excluded: set[str],
) -> str | None:
    for profile in candidates:
        file_id = _onboarding_file(profile)
        if not file_id or file_id in excluded:
            continue
        try:
            card = await send_anketa_card(
                bot, chat_id, profile, format_profile(profile), onboarding_kb(), public=True,
            )
        except TelegramAPIError as exc:
            logger.warning("Не удалось показать пример анкеты на /start: %s", exc)
        else:
            if card is not None:
                return file_id
    return None


async def _configured_onboarding_circles(user_id: int) -> list[dict]:
    profiles = []
    for target_id in config.onboarding_profiles:
        if target_id == user_id:
            continue
        profile = await dating_db.get_profile(target_id)
        if (profile and profile.get("video_note_id") and profile.get("anketa_done")
                and profile.get("is_active") and not profile.get("banned")
                and profile.get("moderation") == dating_db.MOD_APPROVED):
            profiles.append(profile)
    return profiles


async def onboarding_flow(bot: Bot, chat_id: int, user_id: int) -> None:
    """Сначала показывает закрепления по номерам, затем предлагает создать анкету."""
    try:
        # Явное закрепление для /start имеет приоритет в своём слоте.
        pins = [
            profile for profile in (
                *await dating_db.get_onboarding_pins(public=True),
                *await dating_db.get_numbered_onboarding_circles(),
            )
            if profile["slot"] in (0, 1)
            and profile.get("source_user_id", profile.get("user_id")) != user_id
        ]
        reserved = {file_id for profile in pins if (file_id := _onboarding_file(profile))}
        shown: set[str] = set()
        fixed = None

        for slot, gender in enumerate(("female", "male")):
            file_id = await _show_onboarding_candidate(
                bot, chat_id, [profile for profile in pins if profile["slot"] == slot], shown,
            )
            if not file_id:
                if fixed is None:
                    fixed = await _configured_onboarding_circles(user_id)
                excluded = reserved | shown
                file_id = await _show_onboarding_candidate(
                    bot, chat_id, [profile for profile in fixed if profile["gender"] == gender], excluded,
                )
                if not file_id:
                    file_id = await _show_onboarding_candidate(
                        bot, chat_id, await dating_db.random_onboarding_circles(user_id, gender), excluded,
                    )
            if file_id:
                shown.add(file_id)
    except Exception:
        logger.exception("Не удалось подобрать анкеты для знакомства")

    await send_onboarding_cta(bot, chat_id)


async def send_onboarding_cta(bot: Bot, chat_id: int) -> None:
    await bot.send_message(
        chat_id, ONBOARDING_CTA,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="Создать анкету", callback_data="anketa:start"
            )
        ]]),
    )


@router.callback_query(F.data == "onb:cta")
async def cb_onboarding_cta(callback: CallbackQuery, bot: Bot) -> None:
    """Любая оценка демо-анкеты упирается в создание своей."""
    # Без всплывающего окна: оно закрывает экран, а текст и так уходит в чат
    await callback.answer()

    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    await send_onboarding_cta(bot, callback.message.chat.id)


@router.callback_query(F.data == "anketa:start")
async def cb_start_anketa(callback: CallbackQuery, state: FSMContext) -> None:
    """Кнопка «Создать анкету» из приветствия."""
    await callback.answer()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    await start_anketa_wizard(callback.message, state, user=callback.from_user)


@router.message(Command("anketa"))
@router.message(Command("form"))
async def cmd_anketa(message: Message, state: FSMContext) -> None:
    await start_anketa_wizard(message, state)


# Кнопки меню, по которым можно выйти из мастера. Собственные кнопки мастера
# («Всё верно», «Заполнить заново», «Пропустить») сюда не входят.
WIZARD_ESCAPE_TEXTS = MENU_TEXTS - {
    BTN_CONFIRM_YES, BTN_CONFIRM_REDO, BTN_CONFIRM_VIDEO_REDO,
    BTN_CONFIRM_MEDIA_REDO, BTN_CONFIRM_MEDIA_REDO_LEGACY, BTN_SKIP,
}


@router.message(
    StateFilter(AnketaStates, EditStates), F.text.in_(WIZARD_ESCAPE_TEXTS)
)
async def wizard_escape(message: Message, state: FSMContext, bot: Bot) -> None:
    """Позволяет выйти из мастера анкеты, не «застряв» в его шагах.

    Без этого хендлера нажатие «Назад в меню» на шаге ввода имени было бы
    воспринято как само имя — шаги мастера принимают любой текст.
    """
    text = message.text
    if text == BTN_BACK and (await state.get_data()).get("managed"):
        await state.clear()
        if message.from_user.id in config.admin_ids and message.chat.type == "private":
            from handlers.managed_profiles import show_managed_profiles

            await show_managed_profiles(message)
        return
    await state.clear()

    if text in (BTN_SEARCH, "1️⃣ Смотреть анкеты"):
        await cmd_search(message, state, bot)
    elif text == BTN_MY_ANKETA:
        await cmd_my_anketa(message, state, bot)
    elif text == BTN_INCOMING:
        await cmd_incoming(message, state, bot)
    elif text in (BTN_MATCHES, "Мои симпатии", "3️⃣ Мои симпатии"):
        await cmd_matches(message, state, bot)
    elif text in (BTN_EDIT_ANKETA, "✏️ Изменить анкету"):
        await cmd_edit_anketa(message, state)
    elif text in (BTN_NEW_MEDIA, BTN_NEW_CIRCLE, "🎥 Перезаписать кружок"):
        await cmd_new_media(message, state)
    elif text in (BTN_HIDE, BTN_SLEEP):
        await cmd_hide(message, state)
    elif text == BTN_SHOW:
        await cmd_show_again(message, state)
    else:
        await message.answer("Главное меню:", reply_markup=MAIN_MENU)


# ---------- Шаг 1: имя ----------

@router.message(AnketaStates.waiting_name, NotCommand())
async def step_name(message: Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer("Напиши имя текстом 🙂")
        return

    name = message.text.strip()

    if len(name) < 2:
        await message.answer("❌ Имя слишком короткое. Минимум 2 символа.")
        return
    if len(name) > 20:
        await message.answer("❌ Имя слишком длинное. Максимум 20 символов.")
        return
    managed = (await state.get_data()).get("managed", False)
    if managed and not re.fullmatch(r"[А-Яа-яЁёA-Za-z0-9][А-Яа-яЁёA-Za-z0-9 _-]*", name):
        await message.answer("В нике можно использовать буквы, цифры, пробел, дефис и подчёркивание.")
        return
    if not managed and (not is_letters_only(name) or not has_letters(name)):
        await message.answer(
            "❌ В имени только буквы — русские или английские.\n"
            "Например: Анастасия или Kirill"
        )
        return

    ok, error = validate_text(name, "имя")
    if not ok:
        await message.answer(error)
        return

    await state.update_data(name=name)
    await state.set_state(AnketaStates.waiting_age)
    await message.answer(
        "Укажи возраст для анкеты." if managed
        else f"Приятно познакомиться, {esc(name)}!\n\nСколько тебе лет?",
        parse_mode="HTML",
    )


# ---------- Шаг 2: возраст ----------

@router.message(AnketaStates.waiting_age, NotCommand())
async def step_age(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if not (text.isdigit() and 16 <= int(text) <= 99):
        await message.answer("Введи возраст числом от 16 до 99 (например, 21).")
        return

    await state.update_data(age=int(text))
    await state.set_state(AnketaStates.waiting_gender)
    await message.answer("Твой пол:", reply_markup=GENDER_MENU)


# ---------- Шаг 3: пол ----------

@router.message(AnketaStates.waiting_gender, F.text.in_(GENDER_MAP))
async def step_gender(message: Message, state: FSMContext) -> None:
    await state.update_data(gender=GENDER_MAP[message.text])
    await state.set_state(AnketaStates.waiting_looking_for)
    await message.answer("Кого хочешь найти?", reply_markup=LOOKING_FOR_MENU)


@router.message(AnketaStates.waiting_gender, NotCommand())
async def step_gender_wrong(message: Message) -> None:
    await message.answer("Выбери пол кнопкой ниже 👇", reply_markup=GENDER_MENU)


# ---------- Шаг 4: кого ищем ----------

@router.message(AnketaStates.waiting_looking_for, F.text.in_(LOOKING_MAP))
async def step_looking_for(message: Message, state: FSMContext) -> None:
    await state.update_data(looking_for=LOOKING_MAP[message.text])
    await ask_for_bio(message, state)


@router.message(AnketaStates.waiting_looking_for, NotCommand())
async def step_looking_for_wrong(message: Message) -> None:
    await message.answer("Выбери вариант кнопкой ниже 👇", reply_markup=LOOKING_FOR_MENU)


# ---------- Шаг 5: о себе ----------

BIO_PROMPT = (
    "Расскажи о себе коротко — одной фразой.\n\n"
    "<i>До {limit} символов. Можно пропустить.</i>"
)


async def ask_for_bio(message: Message, state: FSMContext) -> None:
    await state.set_state(AnketaStates.waiting_bio)
    managed = (await state.get_data()).get("managed", False)
    await _send_bio_prompt(message, not managed and await economy.is_premium(message.from_user.id))


async def _send_bio_prompt(message: Message, premium: bool) -> None:
    text = BIO_PROMPT.format(limit=config.bio_max_length)
    if premium:
        text += f"\n\n🔗 С Premium можно добавить ссылки. Всего до {BIO_WITH_LINKS_LIMIT} символов со ссылками."
    await message.answer(
        text,
        reply_markup=SKIP_MENU,
        parse_mode="HTML",
    )


@router.message(AnketaStates.waiting_bio, F.text == BTN_SKIP)
@router.message(AnketaStates.waiting_bio, F.text.casefold() == "пропустить")
async def step_bio_skip(message: Message, state: FSMContext) -> None:
    await state.update_data(bio=None)
    await ask_for_media(message, state)


@router.message(AnketaStates.waiting_bio, NotCommand())
async def step_bio(message: Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer("Напиши о себе текстом или нажми «Пропустить».")
        return

    text = message.text.strip()

    managed = (await state.get_data()).get("managed", False)
    premium = not managed and await economy.is_premium(message.from_user.id)
    ok, error = validate_profile_bio(text, config.bio_max_length, premium)
    if not ok:
        await message.answer(error)
        return

    await state.update_data(bio=text)
    await ask_for_media(message, state)


# ---------- Шаг 6: кружок ----------

MODERATION_NOTICE = (
    "📨 <b>Ваша анкета отправлена на модерацию</b> и будет рассмотрена "
    "в течение 1–24 часов!\n\n"
    "Мы заботимся о безопасности каждого пользователя! "
    "Пожалуйста, подождите!\n\n"
    "<i>Как только анкету одобрят, вам придёт уведомление. "
    "А пока можно смотреть анкеты других.</i>"
)


MEDIA_PROMPT = (
    "Пришли <b>одно фото или видео</b> из галереи либо запиши <b>кружок</b>. Покажи своё лицо.\n\n"
    "Чтобы записать кружок, нажми на микрофон у поля ввода, затем зажми значок камеры. "
    "Длительность — от {min_sec} до {max_sec} секунд."
)

INVALID_MEDIA_TEXT = (
    "Пришли фото или видео из галереи либо запиши кружок в Telegram. "
    "Отправь вложение как фото или видео. GIF и документы не подойдут."
)


async def _record_circle_source(*args):
    try:
        await dating_db.record_circle_source(*args)
    except Exception:
        logger.exception("Не удалось сохранить статистику способа создания кружка")


def _media_prompt() -> str:
    return MEDIA_PROMPT.format(min_sec=config.min_circle_seconds, max_sec=config.max_circle_seconds)


async def ask_for_media(message: Message, state: FSMContext) -> None:
    await state.set_state(AnketaStates.waiting_media)
    await message.answer(
        "Последний шаг — фото, видео или кружок.\n\n" + _media_prompt(),
        reply_markup=RECORD_MENU,
        parse_mode="HTML",
    )


def circle_duration(message: Message) -> int:
    """Длительность кружка в секундах.

    Telegram округляет значение, поэтому запись «на 4 секунды» вполне может
    прийти как duration=5. Это не ошибка бота — так отдаёт клиент.
    Значение пишем в лог, чтобы при спорах было видно, что реально пришло.
    """
    note = message.video_note
    duration = int(getattr(note, "duration", 0) or 0)

    logger.info(
        "Кружок от %s: duration=%s сек, file_size=%s, length=%s",
        message.from_user.id,
        duration,
        getattr(note, "file_size", None),
        getattr(note, "length", None),
    )
    return duration


def check_circle_duration(message: Message) -> str | None:
    """Проверяет длительность кружка. Возвращает текст ошибки или None.

    Слишком короткие кружки (случайное нажатие на камеру) в ленте выглядят
    как мусор, поэтому есть нижний порог из настроек.
    """
    duration = circle_duration(message)

    # Некоторые клиенты не передают длительность вовсе. Пропускать такой
    # кружок нельзя - иначе проверку обходит любой, у кого duration = 0.
    if duration <= 0:
        return (
            "⏱ <b>Не удалось определить длительность кружка</b>\n\n"
            "Запиши его заново прямо в этом чате: зажми кнопку камеры "
            f"и держи не меньше {config.min_circle_seconds} секунд."
        )

    if duration < config.min_circle_seconds:
        return (
            f"⏱ <b>Кружок слишком короткий</b> — {duration} сек.\n\n"
            f"Нужно минимум {config.min_circle_seconds} секунд: успей "
            f"поздороваться и сказать пару слов о себе. Запиши ещё раз, "
            f"удерживая кнопку камеры подольше."
        )

    if duration > config.max_circle_seconds:
        return (
            f"⏱ <b>Кружок слишком длинный</b> — {duration} сек.\n\n"
            f"Максимум {config.max_circle_seconds} секунд."
        )

    return None


RESET_REACTIONS_NOTICE = (
    "🔄 <b>Оценки анкеты обнулены</b>\n\n"
    "Новый кружок — новая анкета: прошлые лайки, дизлайки и место в топе "
    "недели сброшены. Взаимные симпатии, которые уже были, тоже разорваны — "
    "если это была ошибка, договоритесь заново."
)


FACE_CHECK_HINT = (
    "🔍 Не удалось автоматически распознать лицо. Проверь предпросмотр. "
    "Если лицо хорошо видно, нажми «Всё верно». Иначе замени вложение."
)

# Бан за явную наготу — единственный автобан в боте. Порог уверенности
# модели (NSFW_CHECK_THRESHOLD) специально высокий: банить нужно только
# явные случаи, а не любое подозрение.


async def media_content_ok(
    message: Message, bot: Bot, file_id: str, *, photo: bool = False,
    video: bool = False, managed: bool = False,
) -> bool:
    """Проверяет медиа анкеты на лицо и явный запрещённый контент."""
    need_face = config.face_check_enabled and video_notes.face_check_available()
    need_nsfw = config.nsfw_check_enabled and nsfw_check.nsfw_check_available()

    if not need_face and not need_nsfw:
        return True

    kind = "фото" if photo else "видео" if video else "кружок"
    status = await message.answer(f"🔍 Проверяю {kind}…")
    try:
        if need_nsfw and await nsfw_check.has_explicit_content(bot, file_id, photo=photo):
            if managed:
                await message.answer("⚠️ Вложение не прошло проверку. Пришли другое фото, видео или кружок.")
                return False
            user_id = message.from_user.id
            reason = f"{kind.capitalize()} содержит откровенный контент, запрещённый правилами"
            media_kind = "photo" if photo else "video" if video else "circle"
            await dating_db.ban_for_media(user_id, reason, media_kind, file_id)
            logger.warning("Автобан за NSFW: пользователь %s, %s", user_id, kind)

            from handlers.premium import ban_notice_kb, ban_notice_text

            await message.answer(
                ban_notice_text(reason), reply_markup=ban_notice_kb(), parse_mode="HTML",
            )
            return False

        if need_face and await video_notes.has_face(bot, file_id, photo=photo) is False:
            await message.answer(FACE_CHECK_HINT)
    finally:
        try:
            await status.delete()
        except Exception:
            pass

    return True


@router.message(AnketaStates.waiting_media, F.video_note)
async def step_circle(message: Message, state: FSMContext, bot: Bot) -> None:
    """Пользователь прислал настоящий кружок — то, что нужно."""
    data = await state.get_data()
    managed = data.get("managed", False)
    if not managed:
        await _record_circle_source(message.from_user.id, "native", "registration", "attempt", data.get("gender"))
    error = check_circle_duration(message)
    if error:
        await message.answer(error, parse_mode="HTML")
        return

    if not await media_content_ok(message, bot, message.video_note.file_id, managed=managed):
        return

    await state.update_data(
        video_note_id=message.video_note.file_id,
        dating_photo_id=None,
        dating_video_id=None,
        circle_duration=circle_duration(message),
        circle_source="native",
    )
    await show_preview(message, state)


async def _save_captioned_media_draft(message: Message, state: FSMContext, bot: Bot) -> bool:
    photo = bool(message.photo)
    file_id = message.photo[-1].file_id if photo else message.video.file_id
    managed = (await state.get_data()).get("managed", False)
    if not await media_content_ok(message, bot, file_id, photo=photo, video=not photo, managed=managed):
        return False
    await state.update_data(
        dating_photo_id=file_id if photo else None,
        dating_video_id=None if photo else file_id,
        video_note_id=None, circle_duration=None, circle_source=None,
    )
    return True


def _valid_profile_draft(data: dict) -> bool:
    if sum(bool(data.get(field)) for field in ("dating_photo_id", "dating_video_id", "video_note_id")) != 1:
        return False
    if data.get("dating_photo_id") or data.get("dating_video_id"):
        return True
    return bool(
        data.get("video_note_id") and data.get("circle_source") == "native"
        and config.min_circle_seconds <= int(data.get("circle_duration") or 0) <= config.max_circle_seconds
    )


async def _publish_legacy_circle(user_id: int, file_id: str, flow: str, gender: str | None) -> None:
    await _record_circle_source(user_id, "native", flow, "confirmed", gender)
    try:
        await db.add_kruzhok(user_id, file_id)
    except Exception:
        logger.exception("Не удалось добавить кружок в старую ленту")


@router.message(AnketaStates.waiting_media, F.photo | F.video)
async def step_captioned_media(message: Message, state: FSMContext, bot: Bot) -> None:
    if await _save_captioned_media_draft(message, state, bot):
        await show_preview(message, state)


@router.message(AnketaStates.waiting_media, NotCommand())
async def step_circle_wrong(message: Message) -> None:
    await message.answer(INVALID_MEDIA_TEXT, parse_mode="HTML")


# ---------- Шаг 7: предпросмотр и подтверждение ----------

async def show_preview(message: Message, state: FSMContext) -> None:
    """Показывает анкету так, как её увидят другие."""
    data = await state.get_data()
    if not data.get("managed"):
        data["premium_until"] = await economy.get_premium_until(message.from_user.id)

    await message.answer("Вот так твою анкету увидят другие 👇")

    await send_anketa_card(message.bot, message.chat.id, data, format_profile(data), CONFIRM_MENU)
    await state.set_state(AnketaStates.waiting_confirm)


@router.message(AnketaStates.waiting_confirm, F.text.in_({BTN_CONFIRM_MEDIA_REDO, BTN_CONFIRM_MEDIA_REDO_LEGACY, BTN_CONFIRM_VIDEO_REDO}))
async def preview_media_redo(message: Message, state: FSMContext) -> None:
    await state.update_data(
        dating_photo_id=None, dating_video_id=None, video_note_id=None, circle_duration=None, circle_source=None,
    )
    await ask_for_media(message, state)


@router.message(AnketaStates.waiting_confirm, F.text == BTN_CONFIRM_REDO)
async def preview_redo(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await start_anketa_wizard(message, state, managed=data.get("managed", False), managed_id=data.get("managed_id"))


@router.message(AnketaStates.waiting_confirm, F.text == BTN_CONFIRM_YES)
async def preview_confirm(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    user_id = message.from_user.id
    managed = data.get("managed", False)
    if managed and (user_id not in config.admin_ids or message.chat.type != "private"):
        await state.clear()
        return

    if not _valid_profile_draft(data):
        await ask_for_media(message, state)
        return

    if len(split_bio_links(data.get("bio") or "")) > 1 and (managed or not await economy.is_premium(user_id)):
        await message.answer("🔗 Для сохранения ссылок нужен активный Premium.")
        await ask_for_bio(message, state)
        return

    # Существующие лайки, мэтчи и бусты сохраняются при обновлении.

    if not managed:
        await db.get_or_create_user(user_id, message.from_user.username)
    saved_id = await dating_db.save_profile(
        user_id=data.get("managed_id") if managed else user_id,
        name=data["name"],
        age=data["age"],
        gender=data["gender"],
        looking_for=data.get("looking_for", "any"),
        bio=data.get("bio"),
        video_note_id=data.get("video_note_id"),
        dating_photo_id=data.get("dating_photo_id"),
        dating_video_id=data.get("dating_video_id"),
        managed_by=user_id if managed else None,
    )

    if managed:
        from handlers.managed_profiles import show_managed_profile

        await state.clear()
        if saved_id is None:
            await message.answer("Анкета уже недоступна. Открой список командой /fakes.", reply_markup=MAIN_MENU)
            return
        await show_managed_profile(message.bot, message.chat.id, saved_id, notice="✅ Анкета сохранена.")
        return

    if data.get("video_note_id"):
        await _publish_legacy_circle(user_id, data["video_note_id"], "registration", data.get("gender"))
        await db.complete_task(user_id, "upload_kruzhok", 0)
    await state.clear()

    if config.moderation_enabled:
        await message.answer(MODERATION_NOTICE, reply_markup=MAIN_MENU, parse_mode="HTML")

        # Сообщаем админам, что появилась новая анкета на проверку
        pending = await dating_db.moderation_count()
        for admin_id in config.admin_ids:
            try:
                await message.bot.send_message(
                    admin_id,
                    f"🆕 Новая анкета на модерации. В очереди: <b>{pending}</b>\n"
                    f"Открыть: /moderation",
                    parse_mode="HTML",
                )
            except Exception:
                pass
    else:
        await message.answer(
            "✅ <b>Анкета готова!</b>\n\n"
            "Теперь ты можешь смотреть другие анкеты, а твоя появится в ленте.",
            reply_markup=MAIN_MENU,
            parse_mode="HTML",
        )


@router.message(AnketaStates.waiting_confirm, NotCommand())
async def preview_wrong(message: Message) -> None:
    await message.answer("Выбери кнопкой ниже 👇", reply_markup=CONFIRM_MENU)


# ==========================================================================
# ЛЕНТА АНКЕТ
# ==========================================================================

# Telegram не принимает кнопку с пустым текстом. Когда на кнопке стоит
# премиум-эмодзи, подпись заменяется невидимым символом — иначе рядом с
# премиум-иконкой торчал бы дубль обычного эмодзи.
ZERO_WIDTH = "\u2060"

# Если Telegram вдруг не примет невидимую подпись, флаг снимается и кнопки
# возвращаются к обычным эмодзи — лента продолжит работать (см. send_profile_card).
_hide_button_labels = True


def _icon_btn(
    fallback: str,
    callback_data: str,
    emoji_id: str = "",
    label: str = "",
    style: str | None = None,
) -> InlineKeyboardButton:
    """Кнопка с премиум-эмодзи.

    Если ID эмодзи задан в .env — показываем только иконку (и подпись, если
    она нужна по смыслу). Если ID нет — обычный эмодзи, интерфейс не поедет.
    """
    if emoji_id and _hide_button_labels and str(emoji_id) not in BROKEN_EMOJI:
        text = label or ZERO_WIDTH
    else:
        text = f"{fallback} {label}".strip() if label else fallback

    btn = InlineKeyboardButton(text=text, callback_data=callback_data)
    if emoji_id and _hide_button_labels and str(emoji_id) not in BROKEN_EMOJI:
        btn.icon_custom_emoji_id = emoji_id
    if style:
        btn.style = style
    return btn


def _card_kb(
    like_cb: str,
    skip_cb: str,
    msg_cb: str,
    toggle_cb: str,
    report_cb: str,
    back_cb: str,
    expanded: bool = False,
) -> InlineKeyboardMarkup:
    """Общая раскладка кнопок под кружком.

    Один конструктор и для ленты, и для тестового показа — иначе они
    расходятся, и предпросмотр перестаёт показывать правду.

        ❤️        👎
        💬        〰️ еще
    После «еще» добавляется третий ряд:
        ⚠️ Пожаловаться   ⬅️ Предыдущая
    """
    rows = [
        [
            _icon_btn("❤️", like_cb, config.icon_like),
            _icon_btn("👎", skip_cb, config.icon_dislike),
        ],
        [
            _icon_btn("💬", msg_cb, config.icon_message),
            # «еще» — намеренно обычный текст со значком 〰️.
            # «свернуть» — с премиум-эмодзи из .env.
            _icon_btn("✖️", toggle_cb, config.icon_collapse, label="свернуть")
            if expanded
            else InlineKeyboardButton(text="〰️ еще", callback_data=toggle_cb),
        ],
    ]

    if expanded:
        rows.append([
            _icon_btn("⚠️", report_cb, config.icon_report, label="Пожаловаться"),
            # Здесь премиум-эмодзи не нужен — только символ «
            InlineKeyboardButton(text="« Предыдущая", callback_data=back_cb),
        ])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def _feed_kb(
    target_id: int, mode: str = "feed", expanded: bool = False
) -> InlineKeyboardMarkup:
    """Кнопки под анкетой в ленте.

    target_id зашит в callback_data, поэтому кнопка всегда относится к своей
    карточке — даже если пользователь пролистал чат назад.
    """
    flag = "i" if mode == "incoming" else "f"
    return _card_kb(
        like_cb=f"feed:like:{target_id}:{flag}",
        skip_cb=f"feed:skip:{target_id}:{flag}",
        msg_cb=f"feed:msg:{target_id}:{flag}",
        toggle_cb=f"feed:{'less' if expanded else 'more'}:{target_id}:{flag}",
        report_cb=f"feed:report:{target_id}:{flag}",
        back_cb=f"feed:back:{target_id}:{flag}",
        expanded=expanded,
    )


async def send_profile_card(
    bot: Bot,
    chat_id: int,
    profile: dict,
    state: FSMContext,
    mode: str = "feed",
    header: str | None = None,
    viewer_id: int | None = None,
    *,
    viewer_premium: bool | None = None,
) -> bool:
    """Показывает анкету и сохраняет ID сообщения с кнопками."""
    if viewer_premium is None:
        viewer_premium = viewer_id is not None and await economy.is_premium(viewer_id)
    text = format_profile(profile, header=header, with_link=viewer_premium)

    global _hide_button_labels
    circle = None
    try:
        if profile.get("video_note_id"):
            circle = await video_notes.send_circle(bot, chat_id, profile["video_note_id"])

        try:
            card = await _send_anketa_description(bot, chat_id, profile, text, _feed_kb(profile["user_id"], mode))
        except TelegramBadRequest as exc:
            error = str(exc).lower()
            if not _hide_button_labels or not any(
                token in error for token in ("button", "document_invalid", "emoji", "text")
            ):
                raise
            _hide_button_labels = False
            card = await _send_anketa_description(bot, chat_id, profile, text, _feed_kb(profile["user_id"], mode))
    except Exception as exc:
        if circle is not None:
            try:
                await circle.delete()
            except Exception:
                pass
        if is_invalid_profile_media(exc):
            logger.warning("Некорректный file_id анкеты %s", profile.get("user_id"))
            return False
        raise

    messages = (circle, card) if circle else (card,)
    if not await track_card(bot, profile["user_id"], chat_id, *messages):
        return False

    # Показ засчитываем только после реальной отправки — битые анкеты
    # не должны съедать дневной лимит.
    if mode == "feed" and viewer_id:
        await economy.register_shown(viewer_id)

    # Состояние нужно, пока карточка на экране: набранный текст уходит
    # адресату вместе с лайком.
    await state.set_state(BrowseStates.viewing)
    await state.update_data(target_id=profile["user_id"], mode=mode, card_message_id=card.message_id)
    return True


async def _push_history(state: FSMContext, target_id: int) -> None:
    """Запоминает просмотренную анкету для кнопки «Предыдущая».

    Храним последние 10 — этого достаточно, а состояние не разрастается.
    """
    data = await state.get_data()
    history = [x for x in data.get("history", []) if x != target_id]
    history.append(target_id)
    await state.update_data(history=history[-10:])


async def _limit_reached(
    bot: Bot, chat_id: int, user_id: int, state: FSMContext
) -> bool:
    """Проверяет дневной лимит анкет. True — лимит исчерпан, лента остановлена.

    У премиума лимита нет: daily_left() возвращает None.
    """
    left = await economy.daily_left(user_id)
    if left is None or left > 0:
        return False

    hours = economy.seconds_to_midnight() // 3600 + 1
    await state.clear()

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text="⭐ Снять лимит — Премиум", callback_data="prem:menu"
            )]
        ]
    )
    await bot.send_message(
        chat_id,
        f"🚦 <b>На сегодня всё</b>\n\n"
        f"Сегодня показано {config.daily_profile_limit} анкет — "
        f"лимит обновится через {hours} ч.\n\n"
        f"С премиумом лимита нет вообще, плюс бесплатный буст каждый день.",
        reply_markup=keyboard,
        parse_mode="HTML",
    )
    return True


async def show_next_profile(
    bot: Bot, chat_id: int, user_id: int, state: FSMContext,
    mode: str | None = None,
) -> None:
    """Показывает следующую анкету только из выбранного раздела."""
    data = await state.get_data()
    mode = mode or data.get("mode", "feed")
    managed_photo_streak = data.get("managed_photo_streak", 0)
    await state.update_data(card_message_id=None, target_id=None, mode=mode)
    await dating_db.touch(user_id)

    # Дневной лимит применяется только к новым анкетам.
    if mode == "feed" and await _limit_reached(bot, chat_id, user_id, state):
        return

    excluded = []
    for _ in range(5):
        header = None
        if mode == "incoming":
            candidate = await dating_db.get_pending_like(user_id, tuple(excluded))
            if not candidate:
                break
            header = (
                f"{pe(config.icon_like_header, '❤️')} "
                f"<b>Твоя анкета кому-то понравилась!</b>"
            )
            if candidate.get("message"):
                header += (
                    f"\n\n{pe(config.icon_message, '💬')} "
                    f"<b>Сообщение от пользователя:</b>\n"
                    f"<i>{esc(candidate['message'])}</i>"
                )
        else:
            candidate = await dating_db.next_candidate(user_id, tuple(excluded))
            if not candidate:
                break
            if (
                managed_photo_streak >= 4
                and dating_db.is_managed_profile_id(candidate["user_id"])
                and candidate.get("dating_photo_id")
                and not candidate.get("priority")
                and (candidate.get("boost_until") or 0) <= int(time.time())
            ):
                video_profile = await dating_db.next_candidate(
                    user_id, tuple(excluded), managed_motion_only=True,
                )
                if video_profile:
                    candidate = video_profile
        if await send_profile_card(
            bot, chat_id, candidate, state, mode=mode, header=header, viewer_id=user_id
        ):
            if mode == "feed" and dating_db.is_managed_profile_id(candidate["user_id"]):
                streak = managed_photo_streak + 1 if candidate.get("dating_photo_id") else 0
                await state.update_data(managed_photo_streak=streak)
            return
        excluded.append(candidate["user_id"])

    await state.clear()
    if excluded:
        await bot.send_message(chat_id, "Некоторые анкеты временно недоступны. Попробуй позже.", reply_markup=MAIN_MENU)
        return

    if mode == "incoming":
        text = (f"{pe(config.icon_liked_you, '💌')} <b>Новых оценок нет.</b>\n\n"
                "Когда кому-то понравится твоя анкета, здесь появится его анкета.")
    else:
        text = (f"{pe(config.icon_empty_feed, '🙈')} <b>Новые анкеты закончились.</b>\n\n"
                "Загляни позже. Входящие лайки ждут в разделе «Меня оценили».")
    await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=MAIN_MENU)
    # Отдельное «Главное меню:» здесь не нужно: клавиатура меню и так
    # висит внизу, а лишнее сообщение только засоряет чат.


@router.message(F.text == BTN_SEARCH)
@router.message(F.text == "1️⃣ Смотреть анкеты")
@router.message(Command("search"))
async def cmd_search(message: Message, state: FSMContext, bot: Bot) -> None:
    profile = await require_profile(message, state)
    if profile is None:
        return

    if not profile.get("is_active"):
        await dating_db.set_active(message.from_user.id, True)
        await message.answer("👀 Твоя анкета снова видна другим.")

    await state.clear()
    if await _gate_blocked(message, bot):
        return

    await show_next_profile(bot, message.chat.id, message.from_user.id, state, mode="feed")


# ---------- Действия в ленте ----------

async def notify_pending_likes(bot: Bot, to_id: int, count: int) -> bool:
    """Общее напоминание о непросмотренных лайках.

    Отправляется фоновой задачей раз в LIKES_DIGEST_HOURS часов, а не на
    каждый лайк: иначе при активной ленте человек получает поток уведомлений.
    """
    word = "анкета понравилась" if count == 1 else "анкет понравились"

    try:
        await bot.send_message(
            to_id,
            f"{pe(config.icon_liked_you, '💌')} <b>Твоя анкета кому-то "
            f"понравилась!</b>\n\n"
            f"Ждут ответа: <b>{count}</b> — посмотри, вдруг взаимно.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="👀 Посмотреть", callback_data="show_likes")]
            ]),
            parse_mode="HTML",
        )
        return True
    except Exception as e:
        logger.debug("Не удалось напомнить %s о лайках: %s", to_id, e)
        return False


# ==========================================================================
# ЗАЗЫВАЮЩИЕ СООБЩЕНИЯ
# ==========================================================================
#
# Короткое сообщение с зелёной кнопкой «Глянуть» раз в TEASER_HOURS часов.
# Тем, у кого есть взаимные симпатии, ведём в «Мои симпатии» — там ждёт
# конкретный человек. Остальных зовём в ленту.

# Ведут в ленту анкет
TEASER_FEED = [
    "там кое-что интересное 👀",
    "может познакомимся? 😊",
    "эй, ответь уже 🥺",
    "новые анкеты уже ждут 🔥",
    "тут появился кто-то в твоём вкусе 😏",
    "не пропусти, там круто! 🔥",
    "кто-то записал новый кружок 🎬",
    "пара минут — и, может, найдёшь своего человека 💫",
    "лента обновилась, загляни 👋",
    "там кое-что для тебя 😌",
]

# Ведут в «Мои симпатии»
TEASER_MATCHES = [
    "у тебя есть взаимная симпатия 💞",
    "кто-то ждёт твоего сообщения 💌",
    "вы понравились друг другу — напиши первым 😉",
    "не тяни, человек ждёт 🥺",
    "твоя пара всё ещё без сообщения 👀",
    "самое время написать 💬",
]


def teaser_kb(target: str) -> InlineKeyboardMarkup:
    """Зелёная кнопка «Глянуть» с премиум-эмодзи."""
    btn = InlineKeyboardButton(text="Глянуть", callback_data=f"go:{target}")
    btn.style = "success"
    if config.icon_emoji_notification:
        btn.icon_custom_emoji_id = config.icon_emoji_notification

    return InlineKeyboardMarkup(inline_keyboard=[[btn]])


@router.callback_query(F.data.startswith("go:"))
async def cb_go(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    """Кнопка «Глянуть»: ведёт в ленту или в «Взаимные симпатии»."""
    target = callback.data.split(":", 1)[1]
    await callback.answer()

    user_id = callback.from_user.id
    chat_id = callback.message.chat.id

    if not await dating_db.has_profile(user_id):
        await callback.message.answer(
            "Сначала заполни анкету — /anketa", reply_markup=MAIN_MENU
        )
        return

    if target == "matches":
        await state.clear()
        await render_matches(bot, chat_id, user_id)
        return

    await state.clear()
    await show_next_profile(bot, chat_id, user_id, state, mode="feed")


async def teaser_tick(bot: Bot) -> int:
    """Рассылает зазывающие сообщения. Возвращает число отправленных."""
    if config.teaser_hours <= 0:
        return 0

    targets = await dating_db.users_for_teaser(
        config.teaser_hours, config.teaser_inactive_hours
    )
    sent = 0

    for row in targets:
        user_id = row["user_id"]
        has_matches = bool(row.get("matches"))

        text = random.choice(TEASER_MATCHES if has_matches else TEASER_FEED)
        target = "matches" if has_matches else "feed"

        try:
            await bot.send_message(user_id, text, reply_markup=teaser_kb(target))
            sent += 1
        except Exception as e:
            logger.debug("Не удалось позвать %s: %s", user_id, e)

        # Отметку ставим в любом случае: если бот заблокирован, нет смысла
        # перебирать этого человека каждый цикл
        await dating_db.mark_teaser_notified(user_id)
        await asyncio.sleep(0.05)

    if sent:
        logger.info("Зазывающих сообщений отправлено: %s", sent)
    return sent


async def likes_digest_tick(bot: Bot) -> int:
    """Рассылает напоминания тем, у кого накопились непросмотренные лайки.

    Вызывается фоновой задачей из main.py. Возвращает число отправленных
    сообщений.
    """
    targets = await dating_db.users_to_notify_about_likes(config.likes_digest_hours)
    sent = 0

    for row in targets:
        if await notify_pending_likes(bot, row["user_id"], row["pending"]):
            sent += 1
        # Отметку ставим в любом случае: если человек заблокировал бота,
        # нет смысла долбиться в него каждый цикл
        await dating_db.mark_likes_notified(row["user_id"])
        await asyncio.sleep(0.05)

    if sent:
        logger.info("Напоминаний о лайках отправлено: %s", sent)
    return sent


async def notify_match(bot: Bot, viewer_id: int, target_id: int) -> None:
    """Сообщает о взаимной симпатии участникам с Telegram-аккаунтом."""
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(
                text="🤝 Взаимные симпатии", callback_data="open_matches"
            )
        ]]
    )

    for user_id, other_id in ((viewer_id, target_id), (target_id, viewer_id)):
        if user_id <= 0:
            continue
        detail = (
            "Тебе ответила анкета бота. Карточка доступна в «Взаимных симпатиях»."
            if dating_db.is_managed_profile_id(other_id)
            else "Вы понравились друг другу. Контакт — в разделе «Взаимные симпатии»."
        )
        try:
            await bot.send_message(
                user_id,
                f"{pe(config.icon_match_header, '🎉')} "
                f"<b>Взаимная симпатия!</b>\n\n"
                + detail,
                reply_markup=keyboard,
                parse_mode="HTML",
            )
        except Exception as e:
            logger.debug("Не удалось отправить мэтч %s: %s", user_id, e)


async def _show_previous(
    bot: Bot, chat_id: int, user_id: int, state: FSMContext
) -> None:
    """Возвращает предыдущую анкету и позволяет изменить решение.

    Решение по ней стирается (и показ, и лайк), поэтому анкету можно
    пересмотреть заново. Состоявшиеся взаимные симпатии не отменяются.
    """
    data = await state.get_data()
    history = list(data.get("history", []))

    if not history:
        await bot.send_message(chat_id, "Предыдущих анкет пока нет.")
        return

    target_id = history.pop()
    await state.update_data(history=history)

    profile = await dating_db.get_profile(target_id)
    if (not dating_db.has_profile_media(profile) or profile.get("banned")
            or not profile.get("is_active") or not profile.get("anketa_done")
            or profile.get("moderation") != "approved"):
        await bot.send_message(chat_id, "Эта анкета больше недоступна.")
        return
    if not await dating_db.undo_decision(user_id, target_id, data.get("mode", "feed")):
        await bot.send_message(chat_id, "Эта анкета уже в другом разделе или стала взаимной симпатией.")
        return

    header = "⬅️ <b>Предыдущая анкета</b>"

    sent = await dating_db.get_sent_message(user_id, target_id)
    if sent:
        header += (
            f"\n<i>Вы уже писали: «{esc(sent)}». "
            "Оценку поменять можно, написать второй раз — нет.</i>"
        )

    await send_profile_card(
        bot, chat_id, profile, state, mode=data.get("mode", "feed"), header=header,
    )


LIKE_HINT = (
    "❤️ Ты поставил лайк анкете.\n\n"
    "Если автор анкеты тоже поставит лайк — появится симпатия, "
    "и вы увидите контакты друг друга."
)


async def _do_like(
    bot: Bot,
    chat_id: int,
    user_id: int,
    target_id: int,
    mode: str,
    state: FSMContext,
    like_message: str | None = None,
) -> None:
    """Лайк: записываем, проверяем взаимность, показываем следующую анкету."""
    if await dating_db.is_profile_blocked(target_id):
        await show_next_profile(bot, chat_id, user_id, state, mode=mode)
        return
    await dating_db.mark_seen(user_id, target_id, "like")
    if mode == "incoming":
        await dating_db.mark_like_seen(target_id, user_id)

    if like_message:
        await dating_db.record_message(user_id, target_id, like_message)
    else:
        # Если анкету вернули и лайкнули заново, прикладываем то сообщение,
        # которое человек уже писал — писать новое ему нельзя
        like_message = await dating_db.get_sent_message(user_id, target_id)

    mutual = await dating_db.add_like(user_id, target_id, like_message)

    await _push_history(state, target_id)

    if mutual:
        await notify_match(bot, user_id, target_id)
    else:
        # Первым лайкам объясняем механику, дальше — короткое подтверждение
        # Механику объясняем только первым лайкам, дальше молчим: карточка
        # и так уходит, а подтверждение на каждый лайк засоряет ленту.
        # Про сам лайк адресата не уведомляем — раз в несколько часов
        # уходит общее напоминание (LIKES_DIGEST_HOURS).
        given = await dating_db.likes_given_count(user_id)
        if given <= config.like_hint_times:
            await bot.send_message(
                chat_id,
                "❤️ Лайк отправлен. При взаимности анкета появится в «Взаимных симпатиях»."
                if dating_db.is_managed_profile_id(target_id) else LIKE_HINT,
            )

    await show_next_profile(bot, chat_id, user_id, state, mode=mode)


async def _do_skip(
    bot: Bot, chat_id: int, user_id: int, target_id: int, mode: str, state: FSMContext
) -> None:
    """Пропуск анкеты."""
    if not await dating_db.is_profile_blocked(target_id):
        await dating_db.mark_seen(user_id, target_id, "dislike")
        if mode == "incoming":
            await dating_db.mark_like_seen(target_id, user_id)
        await _push_history(state, target_id)
    await show_next_profile(bot, chat_id, user_id, state, mode=mode)


async def _do_sleep(bot: Bot, chat_id: int, state: FSMContext) -> None:
    """Выход из ленты."""
    await state.clear()
    await bot.send_message(
        chat_id,
        "💤 Хорошо, отдыхаем.\n\n"
        "Твоя анкета остаётся видимой — если хочешь её спрятать, "
        "выбери «Отдохнуть» в меню.",
        reply_markup=MAIN_MENU,
    )


# ---------- Кнопки под карточкой ----------

@router.callback_query(F.data.startswith("feed:"))
async def cb_feed_action(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    """Обрабатывает ❤️ / 👎 / 💤 / ⚠️ под анкетой.

    target_id берётся из callback_data, а не из состояния: так кнопка всегда
    относится к своей карточке, даже если пользователь пролистал чат назад.
    """
    try:
        _, action, target_raw, flag = callback.data.split(":")
        target_id = int(target_raw)
    except ValueError:
        await callback.answer()
        return

    if not isinstance(callback.message, Message):
        await callback.answer("Эта анкета больше недоступна.")
        return

    mode = "incoming" if flag == "i" else "feed"
    user_id = callback.from_user.id
    chat_id = callback.message.chat.id

    current = await state.get_data()
    if await dating_db.is_profile_blocked(target_id):
        await callback.answer("Эта анкета больше недоступна.")
        try:
            await callback.message.delete()
        except TelegramAPIError:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except TelegramAPIError:
                pass
        if current.get("card_message_id") == callback.message.message_id:
            await show_next_profile(bot, chat_id, user_id, state, mode=mode)
        return
    if (await state.get_state() != BrowseStates.viewing.state or
            current.get("target_id") != target_id or
            current.get("card_message_id") != callback.message.message_id):
        await callback.answer("Анкета уже не активна. Открой ленту заново.")
        return

    # «⋯» и «✖️» только раскрывают/сворачивают кнопки — карточка остаётся
    if action in ("more", "less"):
        await callback.answer()
        try:
            await callback.message.edit_reply_markup(
                reply_markup=_feed_kb(target_id, mode, expanded=action == "more")
            )
        except Exception:
            pass
        return

    if action == "msg":
        # Второй раз написать нельзя — даже после возврата к анкете
        already = await dating_db.get_sent_message(user_id, target_id)
        if already:
            await callback.answer(
                "Вы уже отправили сообщение этому пользователю.", show_alert=True
            )
            return

        await callback.answer()
        await bot.send_message(
            chat_id,
            f"{pe(config.icon_message, '💬')} Напиши сообщение "
            f"(до {config.message_max_length} символов) — "
            "оно уйдёт вместе с лайком, и человек увидит его над твоей анкетой.",
            parse_mode="HTML",
        )
        return

    if action == "back":
        # Возврат к предыдущей анкете — привилегия премиума
        if not await economy.is_premium(user_id):
            await callback.answer(
                "⬅️ Возврат к предыдущей анкете доступен по премиум-подписке.",
                show_alert=True,
            )
            await bot.send_message(
                chat_id,
                "⬅️ <b>Передумали?</b>\n\n"
                "Вернуться к предыдущей анкете и поменять оценку можно "
                "с премиум-подпиской.",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[InlineKeyboardButton(
                        text="⭐ Оформить премиум", callback_data="prem:menu"
                    )]]
                ),
                parse_mode="HTML",
            )
            return

        await callback.answer()
        await _show_previous(bot, chat_id, user_id, state)
        return

    if action == "report":
        await callback.answer()
        await _ask_complaint_reason(bot, chat_id, target_id, mode)
        return

    # Повторно оценить анкету нельзя. Кнопки у карточки убираются сразу
    # после оценки, но старое сообщение могло остаться в чате — проверяем
    # ещё и по базе.
    if action in ("like", "skip"):
        previous = await dating_db.was_seen(user_id, target_id)
        if previous in ("like", "dislike", "report"):
            # Если это был входящий лайк, снимаем его: решение по анкете
            # уже принято, и висеть во входящих ему незачем
            if mode == "incoming":
                await dating_db.mark_like_seen(target_id, user_id)

            verdict = {"like": "лайк", "dislike": "дизлайк", "report": "жалобу"}[previous]
            await callback.answer(
                f"Вы уже поставили {verdict} этой анкете.\n\n"
                "Изменить оценку можно через «⬅️ Предыдущая» — "
                "кнопка доступна по премиум-подписке.",
                show_alert=True,
            )
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
            return

    # Подтверждаем нажатие до сетевого запроса редактирования.
    try:
        await callback.answer()
    except TelegramBadRequest as exc:
        if "query is too old" not in str(exc).lower() and "query id is invalid" not in str(exc).lower():
            raise
    async def clear_old_markup():
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass

    cleanup = asyncio.create_task(clear_old_markup())
    try:
        if action == "like":
            await _do_like(bot, chat_id, user_id, target_id, mode, state)
        elif action == "skip":
            await _do_skip(bot, chat_id, user_id, target_id, mode, state)
        elif action == "sleep":
            await _do_sleep(bot, chat_id, state)
    finally:
        await cleanup


# ---------- Те же действия с обычной клавиатуры (запасной путь) ----------

async def _state_action(message: Message, state: FSMContext):
    """Достаёт target_id/mode из состояния для текстовых кнопок."""
    data = await state.get_data()
    return data.get("target_id"), data.get("mode", "feed")


@router.message(BrowseStates.viewing, F.text == BTN_LIKE)
async def browse_like(message: Message, state: FSMContext, bot: Bot) -> None:
    target_id, mode = await _state_action(message, state)
    if not target_id:
        await show_next_profile(bot, message.chat.id, message.from_user.id, state)
        return
    await _do_like(bot, message.chat.id, message.from_user.id, target_id, mode, state)


@router.message(BrowseStates.viewing, F.text == BTN_DISLIKE)
async def browse_dislike(message: Message, state: FSMContext, bot: Bot) -> None:
    target_id, mode = await _state_action(message, state)
    if not target_id:
        await show_next_profile(bot, message.chat.id, message.from_user.id, state)
        return
    await _do_skip(bot, message.chat.id, message.from_user.id, target_id, mode, state)


@router.message(BrowseStates.viewing, F.text == BTN_SLEEP_SHORT)
async def browse_sleep(message: Message, state: FSMContext, bot: Bot) -> None:
    await _do_sleep(bot, message.chat.id, state)


# ---------- Жалоба ----------

COMPLAINT_REASONS = {
    "spam": "Спам или реклама",
    "adult": "Материал для взрослых",
    "insult": "Оскорбления",
    "fake": "Фейковая анкета",
}


async def _ask_complaint_reason(
    bot: Bot, chat_id: int, target_id: int, mode: str
) -> None:
    flag = "i" if mode == "incoming" else "f"
    buttons = [
        [InlineKeyboardButton(
            text=title, callback_data=f"report:{code}:{target_id}:{flag}"
        )]
        for code, title in COMPLAINT_REASONS.items()
    ]
    buttons.append(
        [InlineKeyboardButton(text="« Отмена", callback_data="report:cancel:0:f")]
    )

    await bot.send_message(
        chat_id,
        "⚠️ <b>На что жалуешься?</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML",
    )


@router.message(BrowseStates.viewing, F.text == BTN_REPORT)
async def browse_report(message: Message, state: FSMContext, bot: Bot) -> None:
    target_id, mode = await _state_action(message, state)
    if not target_id:
        await message.answer("Сначала открой анкету.")
        return
    if await dating_db.is_profile_blocked(target_id):
        await show_next_profile(bot, message.chat.id, message.from_user.id, state, mode=mode)
        return
    await _ask_complaint_reason(bot, message.chat.id, target_id, mode)


@router.callback_query(F.data.startswith("report:"))
async def cb_report(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    parts = callback.data.split(":")
    code = parts[1]
    target_id = int(parts[2]) if len(parts) > 2 else 0
    mode = "incoming" if len(parts) > 3 and parts[3] == "i" else "feed"

    try:
        await callback.message.delete()
    except Exception:
        pass

    if code == "cancel" or not target_id:
        await callback.answer("Отменено")
        return

    user_id = callback.from_user.id
    if await dating_db.is_profile_blocked(target_id):
        await callback.answer("Эта анкета больше недоступна.")
        return
    reason = COMPLAINT_REASONS.get(code, "Другое")

    await dating_db.add_complaint(user_id, target_id, reason)
    await dating_db.mark_seen(user_id, target_id, "report")
    if mode == "incoming":
        await dating_db.mark_like_seen(target_id, user_id)

    await callback.answer("Жалоба отправлена", show_alert=True)

    total = await dating_db.complaints_count(target_id)
    for admin_id in config.admin_ids:
        try:
            await bot.send_message(
                admin_id,
                f"⚠️ Жалоба на анкету <code>{target_id}</code>\n"
                f"Причина: {esc(reason)}\n"
                f"От: <code>{user_id}</code>\n"
                f"Всего жалоб на анкету: {total}",
                parse_mode="HTML",
            )
        except Exception:
            pass

    current = await state.get_data()
    if current.get("target_id") == target_id and current.get("mode") == mode:
        await show_next_profile(bot, callback.message.chat.id, user_id, state, mode=mode)


# ---------- Свободный текст в ленте = лайк с сообщением ----------

@router.message(
    BrowseStates.viewing,
    F.text,
    ~F.text.in_(MENU_TEXTS),
    ~F.text.startswith("/"),
)
async def browse_message_like(message: Message, state: FSMContext, bot: Bot) -> None:
    """Написанный в ленте текст отправляется вместе с лайком.

    Кнопки меню и команды сюда не попадают (см. фильтры) — они обрабатываются
    своими хендлерами, чтобы пользователь мог выйти из ленты в любой момент.
    """
    text = message.text.strip()

    if len(text) > config.message_max_length:
        await message.answer(
            f"Сообщение слишком длинное — {len(text)} символов из "
            f"{config.message_max_length}."
        )
        return

    ok, error = validate_text(text, "сообщение")
    if not ok:
        await message.answer(error)
        return

    target_id, mode = await _state_action(message, state)
    user_id = message.from_user.id

    if not target_id:
        await show_next_profile(bot, message.chat.id, user_id, state)
        return

    already = await dating_db.get_sent_message(user_id, target_id)
    if already:
        await message.answer(
            "✉️ Вы уже отправили сообщение этому пользователю.\n\n"
            "Оценку поменять можно, а написать второй раз — нет."
        )
        return

    await _do_like(
        bot, message.chat.id, user_id, target_id, mode, state, like_message=text,
    )


# ==========================================================================
# ВХОДЯЩИЕ ЛАЙКИ
# ==========================================================================

@router.message(F.text == BTN_INCOMING)
@router.message(Command("likes"))
async def cmd_incoming(message: Message, state: FSMContext, bot: Bot) -> None:
    if not await require_profile(message, state):
        return
    await state.clear()
    await show_next_profile(bot, message.chat.id, message.from_user.id, state, mode="incoming")


@router.callback_query(F.data == "show_likes")
async def cb_show_likes(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    try:
        await callback.message.delete()
    except Exception:
        pass

    if not await dating_db.has_profile(callback.from_user.id):
        await bot.send_message(
            callback.message.chat.id,
            "Сначала создай анкету — тогда сможешь ответить взаимностью.",
        )
        return

    await state.clear()
    await show_next_profile(
        bot, callback.message.chat.id, callback.from_user.id, state, mode="incoming"
    )


# ==========================================================================
# МОЯ АНКЕТА
# ==========================================================================

async def _anketa_kb(profile: dict) -> InlineKeyboardMarkup:
    """Кнопки под анкетой.

    Для фото и видео сюда также входят редактирование, видимость и возврат в меню.
    """
    until = await economy.get_premium_until(profile["user_id"])
    now = int(time.time())

    if until > now:
        # На кнопке нужен короткий срок: «7 дн. 0 ч.» её распирает.
        # Обычную звезду не пишем — слева уже стоит премиум-иконка.
        left = economy.format_premium_left(until)
        if left == "бессрочно":
            premium_text = "Premium · бессрочно"
        else:
            days = max(1, (until - now) // 86400)
            premium_text = f"Premium · {days} дн"
    else:
        premium_text = "Купить премиум"

    premium = InlineKeyboardButton(text=premium_text, callback_data="prem:menu")
    premium.style = "success"
    if config.icon_buy_premium:
        premium.icon_custom_emoji_id = config.icon_buy_premium

    invite = InlineKeyboardButton(text="🎁 Пригласить", callback_data="info:invite")

    boost = InlineKeyboardButton(text="Буст анкеты", callback_data="boost:menu")
    if config.icon_boost:
        boost.icon_custom_emoji_id = config.icon_boost

    rows = [[boost, invite], [premium]]
    if profile.get("dating_photo_id") or profile.get("dating_video_id"):
        is_active = profile.get("is_active")
        rows += [
            [
                InlineKeyboardButton(text=BTN_EDIT_ANKETA, callback_data="anketa:edit"),
                InlineKeyboardButton(
                    text=BTN_HIDE if is_active else "Показать анкету",
                    callback_data="anketa:hide" if is_active else "anketa:show",
                ),
            ],
            [InlineKeyboardButton(text=BTN_BACK, callback_data="dating_menu")],
        ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


FAQ_TEXT = (
    "<b>FAQ</b>\n\n"
    "<b>Что за кружок?</b>\n"
    "Это короткое круглое видео. В анкету можно добавить кружок, фото или обычное видео.\n\n"
    "<b>Как записать?</b>\n"
    "Иконка микрофона справа от поля ввода переключается на камеру долгим "
    "нажатием. Держи от {min_sec} до {max_sec} секунд. Убедись, что в кадре "
    "видно твоё лицо.\n\n"
    "<b>Что такое симпатия?</b>\n"
    "Если вы лайкнули друг друга, бот пришлёт контакты обоим.\n\n"
    "<b>Можно написать первым?</b>\n"
    "С премиумом — да: имя в анкете становится ссылкой на человека, "
    "и взаимной симпатии ждать не нужно.\n\n"
    "<b>Можно ли передумать?</b>\n"
    "Да, кнопка «Предыдущая» под анкетой вернёт её и позволит поменять "
    "оценку. Кнопка доступна с премиумом.\n\n"
    "<b>Сколько анкет в день?</b>\n"
    "{limit} без подписки, с премиумом — без ограничений.\n\n"
    "<b>Что за топ недели?</b>\n"
    "Место в таблице — по числу лайков за текущую неделю. В воскресенье "
    "трое первых получают премиум: {first}, {second} и {third} дн., "
    "и счёт начинается заново. Попадают все автоматически — достаточно "
    "иметь заполненную анкету.\n\n"
    "<b>Что даёт буст?</b>\n"
    "На {boost} минут анкета поднимается в начало ленты — её видят первой. "
    "Если после тебя буст включит кто-то ещё, он встанет выше, а ты "
    "сдвинешься на строчку вниз. С премиумом один буст в сутки бесплатно."
)

RULES_TEXT = (
    "<b>Правила</b>\n\n"
    "1. На фото, видео или в кружке должно быть <b>видно твоё лицо</b>. Используй свои фото и видео.\n"
    "2. Никакого содержимого 18+, насилия и оскорблений.\n"
    "3. Реклама и спам запрещены. Ссылки в описании доступны с Premium.\n"
    "4. Только с 16 лет.\n"
    "5. Не выдавай себя за другого человека.\n\n"
    "На нарушения жалуйся кнопкой «Пожаловаться» под анкетой — жалобы "
    "разбирают администраторы. За нарушение анкету снимают с показа, "
    "при повторе — блокировка."
)


# Текст, который подставляется в пересылаемое приглашение
INVITE_PITCH = (
    "Тут знакомятся по фото, видео и кружкам — загляни"
)


def _info_back_kb() -> InlineKeyboardMarkup:
    """Кнопка возврата к анкете из FAQ и правил."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="« Назад", callback_data="info:back")]
        ]
    )


@router.callback_query(F.data.startswith("info:"))
async def cb_info(callback: CallbackQuery, bot: Bot) -> None:
    """FAQ, правила и возврат к анкете."""
    section = callback.data.split(":", 1)[1]

    if section == "back":
        await callback.answer()
        # Убираем справку и показываем анкету заново
        try:
            await callback.message.delete()
        except Exception:
            pass

        shown = await render_my_anketa(
            bot, callback.message.chat.id, callback.from_user.id
        )
        if not shown:
            await callback.message.answer(
                "Анкета ещё не заполнена — /anketa", reply_markup=MAIN_MENU
            )
        return

    if section == "invite":
        await callback.answer()
        me = await bot.get_me()
        link = f"https://t.me/{me.username}?start={callback.from_user.id}"
        refs = await db.referral_count(callback.from_user.id)

        # Ссылка на самого бота внутри бота бесполезна: нажатие просто
        # отправляет /start в этот же чат. Поэтому даём кнопку «Поделиться»
        # (t.me/share открывает выбор чата) и текст ссылки для копирования.
        share = (
            "https://t.me/share/url"
            f"?url={quote(link)}"
            f"&text={quote(INVITE_PITCH)}"
        )

        await callback.message.answer(
            f"{pe(config.icon_emoji_link, '🔗')} <b>Пригласи друзей</b>\n\n"
            "Отправь ссылку тем, кого хочешь видеть в боте — "
            "чем больше людей, тем живее лента.\n\n"
            f"Уже пришли по ссылке: <b>{refs}</b>\n\n"
            f"<code>{link}</code>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="📨 Поделиться ссылкой", url=share)],
                [InlineKeyboardButton(text="« Назад", callback_data="info:back")],
            ]),
            parse_mode="HTML",
            link_preview_options=NO_PREVIEW,
        )
        return

    if section in {"faq", "help"}:
        text = FAQ_TEXT.format(
            min_sec=config.min_circle_seconds,
            max_sec=config.max_circle_seconds,
            limit=config.daily_profile_limit,
            boost=config.boost_minutes,
            first=config.top_prize_first,
            second=config.top_prize_second,
            third=config.top_prize_third,
        )
        if section == "help":
            text += "\n\n" + RULES_TEXT
    else:
        text = RULES_TEXT

    await callback.answer()
    await callback.message.answer(
        text, reply_markup=_info_back_kb(), parse_mode="HTML"
    )


async def render_my_anketa(bot: Bot, chat_id: int, user_id: int) -> bool:
    """Экран «Твоя анкета».

    Главный принцип: карточка показывает анкету так, как её видят другие.
    Всё служебное — премиум, приглашения, справка — уходит в кнопки.

    Чего здесь намеренно нет:
      * дизлайков — человек на них не влияет, цифра только демотивирует;
      * подписи «Описание:» — текст под именем и так очевидно описание;
      * строки «Анкет в день» — это следствие премиума, а не отдельный факт;
      * «Просмотрено анкет» — метрика собственной активности, она лишь
        подсвечивает, что человек мало сделал;
      * голой ссылки-приглашения — она ломает ритм карточки.

    Возвращает False, если анкеты ещё нет.
    """
    profile = await dating_db.get_profile(user_id)

    if not (dating_db.has_profile_media(profile) and profile.get("anketa_done")):
        return False

    likes = await dating_db.likes_received_count(user_id)
    matches = await dating_db.matches_count(user_id)

    name = esc(profile.get("name") or "Без имени")
    age = profile.get("age") or "?"
    bio = format_profile_bio(profile)

    # Перед именем — эмодзи выбранного пола, как в ленте
    parts = [f"{gender_emoji(profile.get('gender'))} <b>{name}</b>, {age}"]

    if bio:
        # Пустая строка — единственный инструмент группировки в Telegram,
        # им и разделяем вместо второй линии.
        parts.append("")
        # Длинное описание прячем в раскрывающуюся цитату, чтобы карточка
        # не разъезжалась
        parts.append(
            f"<blockquote expandable>{bio}</blockquote>" if len(profile.get("bio") or "") > 70 else bio
        )

    # Статус пишем, только когда анкета скрыта: «показывается» — состояние
    # по умолчанию, сообщать о нём незачем.
    if not profile.get("is_active"):
        parts += ["", f"{pe(config.icon_hidden, '🙈')} Анкета скрыта"]

    boost_until, _ = await economy.get_boost(user_id)
    if boost_until > int(time.time()):
        position = await economy.boost_position(user_id)
        place = "1-е" if position == 1 else f"{position}-е"
        parts += [
            "",
            f"{pe(config.icon_boost, '⚡️')} Буст активен · {place} место · "
            f"ещё {economy.format_boost_left(boost_until)}",
        ]

    # Счётчики показываем всегда, включая нули: пустая карточка выглядит
    # сломанной, а ноль честно говорит, что реакций пока нет.
    # Отделяем пустой строкой — линия на такой короткой карточке лишняя.
    parts += [
        "",
        f"{pe(config.icon_emoji_like, '❤️')} {likes}"
        f" · {pe(config.icon_matches, '🤝')} {matches}",
    ]

    keyboard = await _anketa_kb(profile)
    try:
        await send_anketa_card(
            bot, chat_id, profile, "\n".join(parts), keyboard, circle_markup=MY_ANKETA_MENU,
        )
    except TelegramBadRequest as exc:
        if not is_invalid_profile_media(exc):
            raise
        # Даже если вложение недоступно, его можно заменить.
        await bot.send_message(
            chat_id, "Вложение не открывается. Замени его, чтобы вернуть анкету в ленту.",
            reply_markup=MY_ANKETA_MENU,
        )
    return True


@router.message(F.text == BTN_MY_ANKETA)
@router.message(F.text == "2️⃣ Моя анкета")
@router.message(Command("me"))
async def cmd_my_anketa(message: Message, state: FSMContext, bot: Bot) -> None:
    await state.clear()

    if not await render_my_anketa(bot, message.chat.id, message.from_user.id):
        await start_anketa_wizard(message, state)


@router.message(F.text.in_({BTN_NEW_MEDIA, BTN_NEW_CIRCLE, "🎥 Перезаписать кружок"}))
async def cmd_new_media(message: Message, state: FSMContext) -> None:
    await start_media_edit(message, state, message.from_user)


async def start_media_edit(message: Message, state: FSMContext, user: User) -> None:
    profile = await dating_db.get_profile(user.id)
    if not profile or not profile.get("anketa_done") or not dating_db.has_profile_media(profile):
        await start_anketa_wizard(message, state, user=user)
        return
    await state.clear()
    await state.set_state(EditStates.media)
    await message.answer(
        "Вложение заменится после подтверждения.\n\n" + _media_prompt(),
        reply_markup=RECORD_MENU,
        parse_mode="HTML",
    )


@router.callback_query(F.data.in_({
    "anketa:media", "anketa:edit", "anketa:bio", "anketa:rewrite", "anketa:hide", "anketa:show",
}))
async def cb_anketa_action(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    await state.clear()
    user = callback.from_user
    if callback.data == "anketa:media":
        await start_media_edit(callback.message, state, user)
    elif callback.data == "anketa:edit":
        await show_anketa_edit_menu(callback.message, state, user)
    elif callback.data == "anketa:bio":
        if not await dating_db.has_profile(user.id):
            await start_anketa_wizard(callback.message, state, user=user)
            return
        await state.set_state(EditStates.bio)
        await _send_bio_prompt(callback.message, await economy.is_premium(user.id))
    elif callback.data == "anketa:rewrite":
        await start_anketa_wizard(callback.message, state, user=user)
    elif await dating_db.has_profile(user.id):
        await dating_db.set_active(user.id, callback.data == "anketa:show")
        await render_my_anketa(bot, callback.message.chat.id, user.id)


async def _preview_edit(message: Message, state: FSMContext, profile: dict) -> None:
    data = await state.get_data()
    draft = {
        **profile,
        "video_note_id": data.get("video_note_id"),
        "dating_photo_id": data.get("dating_photo_id"),
        "dating_video_id": data.get("dating_video_id"),
    }
    await send_anketa_card(message.bot, message.chat.id, draft, format_profile(draft), CONFIRM_MENU)
    await state.set_state(EditStates.media_confirm)


@router.message(EditStates.media, F.video_note)
async def edit_circle_done(message: Message, state: FSMContext, bot: Bot) -> None:
    profile = await dating_db.get_profile(message.from_user.id)
    await _record_circle_source(message.from_user.id, "native", "edit", "attempt", (profile or {}).get("gender"))
    error = check_circle_duration(message)
    if error:
        await message.answer(error, parse_mode="HTML")
        return
    if await media_content_ok(message, bot, message.video_note.file_id):
        await state.update_data(
            video_note_id=message.video_note.file_id, dating_photo_id=None, dating_video_id=None,
            circle_duration=circle_duration(message), circle_source="native",
        )
        await _preview_edit(message, state, profile or {})


@router.message(EditStates.media, F.photo | F.video)
async def edit_captioned_media_done(message: Message, state: FSMContext, bot: Bot) -> None:
    if await _save_captioned_media_draft(message, state, bot):
        profile = await dating_db.get_profile(message.from_user.id)
        await _preview_edit(message, state, profile or {})


@router.message(EditStates.media_confirm, F.text.in_({
    BTN_CONFIRM_REDO, BTN_CONFIRM_VIDEO_REDO, BTN_CONFIRM_MEDIA_REDO, BTN_CONFIRM_MEDIA_REDO_LEGACY,
}))
async def edit_media_redo(message: Message, state: FSMContext) -> None:
    await cmd_new_media(message, state)


@router.message(EditStates.media_confirm, F.text == BTN_CONFIRM_YES)
async def edit_media_confirm(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    user_id = message.from_user.id
    if not _valid_profile_draft(data):
        await cmd_new_media(message, state)
        return

    note_id = data.get("video_note_id")
    if not await dating_db.replace_profile_media(
        user_id, video_note_id=note_id, dating_photo_id=data.get("dating_photo_id"),
        dating_video_id=data.get("dating_video_id"),
    ):
        await start_anketa_wizard(message, state)
        return
    if note_id:
        profile = await dating_db.get_profile(user_id)
        await _publish_legacy_circle(user_id, note_id, "edit", (profile or {}).get("gender"))

    await state.clear()
    await message.answer(
        MODERATION_NOTICE if config.moderation_enabled else "✅ Анкета обновлена!",
        reply_markup=MAIN_MENU,
        parse_mode="HTML",
    )


@router.message(EditStates.media, NotCommand())
async def edit_media_wrong(message: Message) -> None:
    await message.answer(INVALID_MEDIA_TEXT)


@router.message(EditStates.media_confirm, NotCommand())
async def edit_confirm_wrong(message: Message) -> None:
    await message.answer("Подтверди новый вариант анкеты или замени вложение.", reply_markup=CONFIRM_MENU)


@router.message(F.text == BTN_EDIT_ANKETA)
@router.message(F.text == "✏️ Изменить анкету")
async def cmd_edit_anketa(message: Message, state: FSMContext) -> None:
    await show_anketa_edit_menu(message, state, message.from_user)


async def show_anketa_edit_menu(message: Message, state: FSMContext, user: User) -> None:
    if not await dating_db.has_profile(user.id):
        await start_anketa_wizard(message, state, user=user)
        return

    await state.clear()
    await message.answer(
        "Что изменить в анкете?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="Фото, видео или кружок", callback_data="anketa:media"),
                InlineKeyboardButton(text="Описание", callback_data="anketa:bio"),
            ],
            [InlineKeyboardButton(text="Заполнить заново", callback_data="anketa:rewrite")],
            [InlineKeyboardButton(text="« Назад", callback_data="info:back")],
        ]),
    )


@router.message(EditStates.bio, NotCommand())
async def edit_bio_done(message: Message, state: FSMContext) -> None:
    user_id = message.from_user.id
    if not message.text:
        await message.answer("Напиши описание текстом или нажми «Пропустить», чтобы очистить его.")
        return
    bio = message.text.strip()
    if bio == BTN_SKIP or bio.casefold() == "пропустить":
        bio = None
    if bio is not None:
        ok, error = validate_profile_bio(bio, config.bio_max_length, await economy.is_premium(user_id))
        if not ok:
            await message.answer(error)
            return
    if not await dating_db.update_profile_bio(user_id, bio):
        await message.answer("Описание не сохранено. Проверь, что анкета заполнена и Premium активен, если в описании есть ссылки.")
        return
    await state.clear()
    await message.answer(
        MODERATION_NOTICE if config.moderation_enabled else "✅ Описание обновлено.",
        reply_markup=MAIN_MENU,
        parse_mode="HTML",
    )


@router.message(F.text == BTN_HIDE)
@router.message(F.text == "🙈 Скрыть анкету")
@router.message(F.text == BTN_SLEEP)
@router.message(F.text == "4️⃣ Отдохнуть")
async def cmd_hide(message: Message, state: FSMContext) -> None:
    await state.clear()
    await dating_db.set_active(message.from_user.id, False)
    await message.answer(
        f"{pe(config.icon_hidden, '🙈')} <b>Анкета скрыта.</b>\n\n"
        "Её больше не показывают другим. Когда захочешь вернуться — "
        "нажми кнопку ниже.",
        reply_markup=SLEEP_MENU,
        parse_mode="HTML",
    )


@router.message(F.text == BTN_SHOW)
async def cmd_show_again(message: Message, state: FSMContext) -> None:
    await state.clear()
    if not await dating_db.has_profile(message.from_user.id):
        await start_anketa_wizard(message, state)
        return

    await dating_db.set_active(message.from_user.id, True)
    await message.answer(
        "👀 Анкета снова показывается другим!", reply_markup=MAIN_MENU
    )


# ==========================================================================
# МОИ СИМПАТИИ
# ==========================================================================

def _match_kb(left: int) -> InlineKeyboardMarkup | None:
    """Кнопка «Далее», пока есть непросмотренные симпатии."""
    if left <= 0:
        return None

    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=f"Далее ({left})", callback_data="match:next")
    ]])


async def send_match_card(bot: Bot, chat_id: int, user_id: int) -> bool:
    """Показывает первую НЕпросмотренную симпатию и помечает её просмотренной.

    Раздел работает как входящие: открытая карточка из списка уходит.
    Индекс не нужен — всегда берём первую из оставшихся.

    Каждая карточка уходит новым сообщением, предыдущие остаются в чате.
    False — непросмотренных больше нет.
    """
    matches = await dating_db.get_matches(user_id, limit=50)
    if not matches:
        return False

    match = matches[0]

    left = len(matches) - 1
    header = f"{pe(config.icon_matches, '🤝')} <b>Взаимная симпатия</b>"
    if left:
        header += f" · осталось {left}"

    text = format_profile(match, header=header, with_link=True)
    try:
        card = await send_anketa_card(bot, chat_id, match, text, _match_kb(left), public=True)
    except TelegramBadRequest as exc:
        if not is_invalid_profile_media(exc):
            raise
        card = await send_html(bot, chat_id, text, reply_markup=_match_kb(left), link_preview_options=NO_PREVIEW)
        if not await track_card(bot, match["user_id"], chat_id, card):
            return False

    if card is None:
        return False
    await dating_db.mark_match_seen(user_id, match["user_id"])
    return True


async def render_matches(bot: Bot, chat_id: int, user_id: int) -> None:
    """Раздел «Взаимные симпатии» — первая непросмотренная карточка.

    Про непросмотренные лайки здесь не пишем: об этом напоминает общее
    сообщение раз в несколько часов (см. фоновую задачу в main.py).
    """
    if await send_match_card(bot, chat_id, user_id):
        return

    text = (
        f"Новых симпатий нет {pe(config.icon_no_matches, '🙃')}\n\n"
        f"Смотри анкеты и ставь {pe(config.icon_like_header, '❤️')} — "
        "как только симпатия окажется взаимной, она появится здесь."
    )
    await bot.send_message(chat_id, text, reply_markup=MAIN_MENU, parse_mode="HTML")


@router.callback_query(F.data.startswith("match:"))
async def cb_match_next(callback: CallbackQuery, bot: Bot) -> None:
    """Следующая симпатия — новым сообщением, предыдущие остаются в чате."""
    await callback.answer()

    # У показанной карточки кнопку убираем, чтобы не нажали дважды
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    shown = await send_match_card(
        bot, callback.message.chat.id, callback.from_user.id
    )
    if not shown:
        await callback.message.answer("Это была последняя симпатия.")


@router.message(F.text == BTN_MATCHES)
@router.message(F.text == "Мои симпатии")
@router.message(F.text == "3️⃣ Мои симпатии")
@router.message(Command("matches"))
async def cmd_matches(message: Message, state: FSMContext, bot: Bot) -> None:
    await state.clear()
    await render_matches(bot, message.chat.id, message.from_user.id)


@router.callback_query(F.data == "open_matches")
async def cb_open_matches(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    """Кнопка «Взаимные симпатии» из уведомления о взаимной симпатии."""
    await callback.answer()
    await state.clear()
    await render_matches(bot, callback.message.chat.id, callback.from_user.id)


# ==========================================================================
# НАВИГАЦИЯ
# ==========================================================================

@router.message(F.text == BTN_BACK)
@router.message(Command("menu"))
async def cmd_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Главное меню:", reply_markup=MAIN_MENU)


@router.callback_query(F.data == "dating_menu")
async def cb_menu(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.clear()
    await callback.message.answer("Главное меню:", reply_markup=MAIN_MENU)


# ==========================================================================
# ПОДСТРАХОВКА: кнопки ленты нажали вне режима просмотра
# ==========================================================================

@router.message(F.text.in_({BTN_LIKE, BTN_DISLIKE, BTN_REPORT}))
async def stale_browse_button(message: Message, state: FSMContext, bot: Bot) -> None:
    """Пользователь нажал ❤️/👎 по старой клавиатуре — просто открываем ленту."""
    await cmd_search(message, state, bot)


@router.message(F.text == BTN_SLEEP_SHORT)
async def stale_sleep_button(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Главное меню:", reply_markup=MAIN_MENU)


# ==========================================================================
# ==========================================================================
# ТЕСТОВЫЙ ПОКАЗ АНКЕТЫ
# ==========================================================================

# Демо-анкета на случай, когда своей ещё нет: кружок подставляется из любой
# готовой анкеты в базе, остальное — вымышленное.
DEMO_PROFILE = {
    "user_id": 0,
    "username": None,
    "name": "Тестовая Анкета",
    "age": 21,
    "gender": "female",
    "looking_for": "any",
    "bio": "Так выглядит описание до 50 символов",
    "premium_until": 0,
}


def _demo_kb(expanded: bool = False) -> InlineKeyboardMarkup:
    """Та же раскладка и те же премиум-эмодзи, что в ленте, но без записи."""
    return _card_kb(
        like_cb="demo:like",
        skip_cb="demo:skip",
        msg_cb="demo:msg",
        toggle_cb=f"demo:{'less' if expanded else 'more'}",
        report_cb="demo:report",
        back_cb="demo:back",
        expanded=expanded,
    )


async def _pick_demo_circle() -> str | None:
    """Берёт любой рабочий кружок из базы для демонстрации."""
    return await dating_db.any_circle()


@admin_commands.message(Command("testanketa"))
@admin_commands.message(Command("preview"))
async def cmd_test_anketa(message: Message, bot: Bot) -> None:
    """Показывает анкету так, как её видят другие, ничего не записывая.

    Варианты вызова:
        /testanketa            — своя анкета
        /testanketa 123456789  — анкета пользователя по ID (только админ)
        /testanketa demo       — вымышленная анкета, если своей ещё нет

    Это именно предпросмотр: лайки, показы и дневной лимит не трогаются,
    кнопки отвечают заглушкой. Удобно проверять вёрстку после правок.
    """
    user_id = message.from_user.id
    parts = (message.text or "").split()
    arg = parts[1].lower() if len(parts) > 1 else ""

    profile: dict | None = None
    source = ""

    if arg == "demo":
        profile = dict(DEMO_PROFILE)
        profile["video_note_id"] = await _pick_demo_circle()
        if not profile["video_note_id"]:
            samples = await dating_db.random_profiles(user_id, limit=1)
            if samples:
                profile["dating_photo_id"] = samples[0].get("dating_photo_id")
                profile["dating_video_id"] = samples[0].get("dating_video_id")
        source = "вымышленная анкета"

    elif arg.isdigit():
        if user_id not in config.admin_ids:
            await message.answer("Чужие анкеты может смотреть только админ.")
            return
        profile = await dating_db.get_profile(int(arg))
        source = f"анкета <code>{arg}</code>"
        if not profile:
            await message.answer("Пользователь не найден.")
            return

    else:
        profile = await dating_db.get_profile(user_id)
        source = "твоя анкета"
        if not dating_db.has_profile_media(profile):
            await message.answer(
                "У тебя ещё нет анкеты.\n\n"
                "Заполни её — /anketa, или посмотри демо — /testanketa demo"
            )
            return

    if not dating_db.has_profile_media(profile):
        await message.answer(
            "Не нашёл ни одной анкеты для показа.\n"
            "Сначала нужна хотя бы одна заполненная анкета."
        )
        return

    await message.answer(
        f"🧪 <b>Тестовый показ</b> — {source}\n"
        "<i>Ниже анкета выглядит ровно так, как её видят в ленте. "
        "Кнопки ничего не записывают.</i>",
        parse_mode="HTML",
    )

    try:
        await send_anketa_card(bot, message.chat.id, profile, format_profile(profile), _demo_kb())
    except TelegramBadRequest as exc:
        if not is_invalid_profile_media(exc):
            raise
        logger.warning("Тестовый показ: недоступно вложение анкеты %s", profile.get("user_id"))
        await message.answer("⚠️ Вложение анкеты не открывается.")


@router.callback_query(F.data.startswith("demo:"))
async def cb_demo(callback: CallbackQuery) -> None:
    """Кнопки тестового показа: только раскрытие, без записи в базу."""
    action = callback.data.split(":", 1)[1]

    if action in ("more", "less"):
        await callback.answer()
        try:
            await callback.message.edit_reply_markup(
                reply_markup=_demo_kb(expanded=action == "more")
            )
        except Exception:
            pass
        return

    names = {
        "like": "лайк", "skip": "дизлайк", "msg": "сообщение",
        "report": "жалоба", "back": "предыдущая анкета",
    }
    await callback.answer(
        f"🧪 Тестовый показ: «{names.get(action, action)}» ничего не записывает.",
        show_alert=True,
    )


# ==========================================================================
# АДМИНСКАЯ СТАТИСТИКА ПО ЗНАКОМСТВАМ
# ==========================================================================

@admin_commands.message(Command("circlestats"))
async def cmd_circle_stats(message: Message) -> None:
    if message.from_user.id not in config.admin_ids:
        return
    rows = await dating_db.circle_source_stats()
    lines = ["📊 <b>Способ создания кружков</b>", "После установки обновления:"]
    for r in rows:
        lines.append(f"• {r['gender'] or '?'} / {r['flow']} / {r['source']} / {r['stage']}: {r['total']} событий, {r['people']} пользователей")
    await message.answer("\n".join(lines) if rows else "Пока нет данных по новым кружкам.", parse_mode="HTML")


@admin_commands.message(Command("dstats"))
async def cmd_dating_stats(message: Message) -> None:
    if message.from_user.id not in config.admin_ids:
        return

    stats = await dating_db.dating_stats()

    await message.answer(
        "📊 <b>Статистика знакомств</b>\n\n"
        f"🪪 Анкет с фото, видео или кружком: <b>{stats['profiles']}</b>\n"
        f"👀 Активных (показываются): <b>{stats['active']}</b>\n"
        f"❤️ Лайков всего: <b>{stats['likes']}</b>\n"
        f"🤝 Взаимных симпатий: <b>{stats['matches']}</b>\n"
        f"⚠️ Жалоб: <b>{stats['complaints']}</b>",
        parse_mode="HTML",
    )


# ==========================================================================
# ОЧИСТКА БАЗЫ (админ)
# ==========================================================================

@admin_commands.message(Command("cleanup"))
async def cmd_cleanup(message: Message, bot: Bot) -> None:
    """Показывает состояние базы и предлагает почистить мёртвые кружки.

    file_id в Telegram привязан к конкретному боту: если база приехала
    с другого токена, все сохранённые кружки мертвы и лента показывает
    ошибки. Эта команда находит и убирает такие записи.
    """
    if message.from_user.id not in config.admin_ids:
        return

    status = await message.answer("⏳ Смотрю, что в базе...")
    report = await maintenance.collect_report()

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text="🔍 Проверить кружки в Telegram",
                callback_data="cleanup:scan",
            )],
            [InlineKeyboardButton(
                text="🧹 Почистить мусор (быстро)",
                callback_data="cleanup:fast",
            )],
            [InlineKeyboardButton(
                text="🎯 Обнулить задания всем",
                callback_data="cleanup:tasks",
            )],
            [InlineKeyboardButton(
                text="« Отмена", callback_data="cleanup:cancel"
            )],
        ]
    )

    tasks = await maintenance.tasks_report()
    tasks_line = (
        "\n\n🎯 Записей о прогрессе заданий: "
        + (", ".join(f"{t} — {n}" for t, n in tasks.items()) if tasks else "нет")
    )

    await status.edit_text(
        "🗄 <b>Состояние базы</b>\n\n"
        + maintenance.format_report(report)
        + tasks_line
        + "\n\n<i>«Проверить кружки» опрашивает Telegram по каждому file_id "
          "и удаляет мёртвые — это самый надёжный вариант, но на большой базе "
          "занимает время.</i>",
        reply_markup=keyboard,
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("cleanup:"))
async def cb_cleanup(callback: CallbackQuery, bot: Bot) -> None:
    if callback.from_user.id not in config.admin_ids:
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

    if action == "tasks":
        removed = await maintenance.reset_tasks()
        total = sum(removed.values())
        await callback.answer(f"Удалено записей: {total}", show_alert=True)
        try:
            await callback.message.edit_text(
                "🎯 <b>Прогресс заданий обнулён</b>\n\n"
                + (
                    "\n".join(f"• {t}: {n}" for t, n in removed.items())
                    if removed
                    else "Записей не было."
                )
                + "\n\nТеперь у всех задания начинаются с нуля.",
                parse_mode="HTML",
            )
        except Exception:
            pass
        return

    await callback.answer("Запускаю...")

    is_alive = None
    if action == "scan":
        from aiogram.exceptions import TelegramAPIError

        # Мёртвым считаем только тот file_id, который Telegram явно не знает.
        # Любая другая ошибка — таймаут, лимит, обрыв сети — это НЕ повод
        # удалять кружок и обнулять анкету: так за один сбой можно снести
        # всю базу. В сомнительных случаях считаем кружок живым.
        DEAD_MARKERS = (
            "wrong file identifier",
            "file not found",
            "wrong remote file",
            "file_id doesn't correspond",
        )

        async def is_alive(file_id: str) -> bool:
            for attempt in range(2):
                try:
                    await bot.get_file(file_id)
                    return True
                except TelegramAPIError as e:
                    text = str(e).lower()
                    if any(marker in text for marker in DEAD_MARKERS):
                        return False

                    logger.warning(
                        "Проверка %s: непонятная ошибка (%s) — считаю живым",
                        file_id[:16], e,
                    )
                    if attempt == 0:
                        await asyncio.sleep(1)
                except Exception as e:
                    logger.warning("Проверка %s сорвалась: %s", file_id[:16], e)
                    return True

            return True

        try:
            await callback.message.edit_text(
                "⏳ Проверяю кружки в Telegram, это может занять минуту..."
            )
        except Exception:
            pass

    stats = await maintenance.run_cleanup(is_alive=is_alive, apply=True)
    backup = stats.pop("_backup", None)
    report = await maintenance.collect_report()

    text = (
        maintenance.format_cleanup(stats, applied=True)
        + (f"\n\n💾 Копия базы до очистки:\n<code>{backup}</code>" if backup else "")
        + "\n\n<b>Стало:</b>\n"
        + maintenance.format_report(report)
    )

    try:
        await callback.message.edit_text(text, parse_mode="HTML")
    except Exception:
        await callback.message.answer(text, parse_mode="HTML")


@admin_commands.message(Command("resettasks"))
async def cmd_reset_tasks(message: Message) -> None:
    """/resettasks [user_id] — обнулить прогресс заданий.

    Без аргумента сбрасывает себе, с user_id — конкретному пользователю,
    с «all» — всем сразу.
    """
    if message.from_user.id not in config.admin_ids:
        return

    parts = (message.text or "").split()
    target: int | None = message.from_user.id

    if len(parts) > 1:
        if parts[1].lower() == "all":
            target = None
        elif parts[1].lstrip("-").isdigit():
            target = int(parts[1])
        else:
            await message.answer("Формат: /resettasks [user_id|all]")
            return

    removed = await maintenance.reset_tasks(target)
    who = "всем" if target is None else f"<code>{target}</code>"

    await message.answer(
        f"🎯 Прогресс заданий обнулён {who}.\n"
        + (
            "\n".join(f"• {t}: {n}" for t, n in removed.items())
            if removed
            else "Записей не было."
        ),
        parse_mode="HTML",
    )


# ==========================================================================
# ТОП НЕДЕЛИ
# ==========================================================================
#
# Место — по числу лайков, полученных за текущую неделю. Считаем именно за
# неделю, а не за всё время: иначе таблица застынет, те кто пришёл первым
# накопят лайков навсегда, и новичкам не подняться.
#
# По итогам недели премиум получают первые трое в каждой категории.

MEDAL_FALLBACK = {1: "🥇", 2: "🥈", 3: "🥉"}


def medal(place: int) -> str:
    """Премиум-медаль за место. Ниже третьего — просто номер."""
    icons = {
        1: config.icon_place_1,
        2: config.icon_place_2,
        3: config.icon_place_3,
    }
    if place in icons:
        return pe(icons[place], MEDAL_FALLBACK[place])
    return f"{place}."


def top_time_left() -> str:
    """Сколько осталось до конца недели."""
    left = dating_db.season_ends_at() - int(time.time())
    if left <= 0:
        return "меньше часа"

    days, rest = divmod(left, 86400)
    hours = rest // 3600
    if days:
        return f"{days} дн. {hours} ч."
    return f"{hours} ч." if hours else "меньше часа"


TOP_GENDERS = {"female": "Девушки", "male": "Парни"}
TOP_SIZE = 3


def top_categories_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=label, callback_data=f"top:{gender}:0")
        for gender, label in TOP_GENDERS.items()
    ]])


async def build_top_text(user_id: int) -> str:
    """Шапка экрана топа с правилами, призами и своим местом."""
    ranking = await dating_db.top_position(user_id)
    text = (
        f"{pe(config.icon_cup, '🏆')} <b>Топ недели</b>\n\n"
        "Парни и девушки соревнуются отдельно. Место зависит от числа лайков за неделю. "
        "Участвуют анкеты с фото, видео и кружками.\n\n"
        "<b>Призы в каждой категории</b>\n"
        f"{medal(1)} 1 место — премиум на {config.top_prize_first} дн.\n"
        f"{medal(2)} 2 место — премиум на {config.top_prize_second} дн.\n"
        f"{medal(3)} 3 место — премиум на {config.top_prize_third} дн.\n\n"
        f"{pe(config.icon_timer, '⏳')} До конца недели: <b>{top_time_left()}</b>"
    )

    if ranking:
        place = ranking["place"]
        mark = medal(place) if place <= TOP_SIZE else "📍"
        text += (
            f"\n\n<b>Твой топ · {TOP_GENDERS[ranking['gender']]}</b>\n"
            f"{mark} Место: <b>{place}</b>\n"
            f"{pe(config.icon_emoji_like, '❤️')} Лайков за неделю: <b>{ranking['likes']}</b>"
        )
    else:
        text += "\n\n<i>Твоего места в топе пока нет.</i>"

    return text


@router.message(F.text == BTN_TOP)
@router.message(Command("top"))
async def cmd_top(message: Message, state: FSMContext, bot: Bot) -> None:
    await state.clear()

    if not await dating_db.has_profile(message.from_user.id):
        await start_anketa_wizard(message, state)
        return

    await send_html(
        bot, message.chat.id, await build_top_text(message.from_user.id),
        reply_markup=top_categories_kb(),
    )


@router.callback_query(F.data == "top:menu")
@router.callback_query(F.data.regexp(r"^top:[0-9]+$"))
async def cb_top_menu(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        await send_html(
            bot, callback.message.chat.id, await build_top_text(callback.from_user.id),
            reply_markup=top_categories_kb(),
        )


async def send_top_card(bot: Bot, chat_id: int, gender: str, index: int) -> None:
    """Показывает одну анкету из топа с местом и числом лайков."""
    top = await dating_db.top_by_likes(gender, limit=TOP_SIZE)

    if not top:
        await bot.send_message(
            chat_id,
            "В этой категории за неделю ещё никто не получил лайков.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="« В топ", callback_data="top:menu")]
            ]),
        )
        return

    if index >= len(top):
        await bot.send_message(chat_id, "Это был последний участник топа.")
        return

    member = top[index]
    place = index + 1

    # У первого места вместо медали — кубок: он и так означает победу,
    # три значка подряд выглядели перегружено
    if place == 1:
        header = f"{pe(config.icon_cup, '🏆')} <b>1 место</b>"
    else:
        header = f"{medal(place)} <b>{place} место</b>"

    text = (
        format_profile(member, header=f"{header} · {TOP_GENDERS[gender]}")
        + f"\n\n{pe(config.icon_emoji_like, '❤️')} Лайков за неделю: "
          f"<b>{member['likes']}</b>"
    )

    # Пока есть следующее место — «Далее», на последнем — выход в меню,
    # чтобы человек не оставался в тупике с одной прочитанной карточкой
    if index + 1 < len(top):
        button = InlineKeyboardButton(
            text="Далее", callback_data=f"top:{gender}:{index + 1}"
        )
    else:
        button = InlineKeyboardButton(
            text="« Вернуться в меню", callback_data="dating_menu"
        )

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [button],
        [InlineKeyboardButton(text="« К категориям", callback_data="top:menu")],
    ])
    try:
        await send_anketa_card(bot, chat_id, member, text, keyboard, public=True)
    except TelegramBadRequest as exc:
        if not is_invalid_profile_media(exc):
            raise
        card = await send_html(bot, chat_id, text, reply_markup=keyboard)
        await track_card(bot, member["user_id"], chat_id, card)


@router.callback_query(F.data == "top:me")
async def cb_top_me(callback: CallbackQuery, bot: Bot) -> None:
    """Моё место в таблице."""
    if not isinstance(callback.message, Message):
        await callback.answer()
        return
    ranking = await dating_db.top_position(callback.from_user.id)
    if not ranking:
        await callback.answer("Твоего места в топе пока нет.", show_alert=True)
        return

    await callback.answer()
    place = ranking["place"]
    likes = ranking["likes"]
    gender = ranking["gender"]
    total = ranking["participants"]
    mark = medal(place) if place <= TOP_SIZE else "📍"

    if place == 1:
        tail = f"Если удержишь первое место, получишь премиум на {config.top_prize_first} дн."
    elif place <= TOP_SIZE:
        tail = "Ты в призовой тройке."
    else:
        leaders = await dating_db.top_by_likes(gender, limit=TOP_SIZE)
        need = leaders[-1]["likes"] - likes + 1 if len(leaders) == TOP_SIZE else 1
        tail = f"До призовой тройки не хватает <b>{max(1, need)}</b> лайков."

    await send_html(
        bot, callback.message.chat.id,
        f"{mark} <b>Твоё место: {place}</b> из {total}\n"
        f"{pe(config.icon_emoji_like, '❤️')} Лайков за неделю: <b>{likes}</b>\n"
        f"{pe(config.icon_timer, '⏳')} До конца недели: "
        f"<b>{top_time_left()}</b>\n\n" + tail,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🏆 Смотреть топ", callback_data=f"top:{gender}:0")],
            [InlineKeyboardButton(text="« В топ", callback_data="top:menu")],
        ]),
    )


@router.callback_query(F.data.regexp(r"^top:(female|male):[0-9]+$"))
async def cb_top_page(callback: CallbackQuery, bot: Bot) -> None:
    """Листает выбранную категорию топа."""
    await callback.answer()
    if not isinstance(callback.message, Message):
        return

    _, gender, index = callback.data.split(":")
    if int(index) > 0:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except TelegramAPIError:
            pass

    await send_top_card(bot, callback.message.chat.id, gender, int(index))


async def top_finish_tick(bot: Bot) -> int:
    """Выдаёт недельные призы обеим категориям и сообщает победителям."""
    previous = dating_db.current_season() - 1
    prizes = (config.top_prize_first, config.top_prize_second, config.top_prize_third)
    awarded = await dating_db.award_top_season(previous, prizes)

    for member in awarded:
        user_id, place, days = member["user_id"], member["place"], member["days"]

        try:
            await send_html(
                bot, user_id,
                f"{medal(place)} <b>{place} место в топе недели · {TOP_GENDERS[member['gender']]}</b>\n\n"
                f"Лайков за неделю: <b>{member['likes']}</b>\n"
                f"Награда: премиум на <b>{days} дн.</b> — уже активирован.\n\n"
                "Новая неделя началась — счёт с нуля у всех.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="В топ", callback_data="top:menu")]
                ]),
            )
        except Exception as e:
            logger.debug("Не удалось поздравить %s: %s", user_id, e)

        await asyncio.sleep(0.05)

    if awarded:
        logger.info("Топ: неделя %s закрыта, награждено %s", previous, len(awarded))

    return len(awarded)
