"""
handlers/premium.py — вкладка «Премиум» вместо старого магазина монет.

Подписка покупается напрямую за Telegram Stars, без промежуточной валюты:
пользователь жмёт тариф → приходит счёт → после оплаты премиум включается.

Про монеты. Они остались в базе и используются старым режимом «просто кружки»
(он выключен по умолчанию), но из главного меню больше не продаются — вкладка
теперь про подписку. Покупка монет доступна командой /shop.

Обмена монет на звёзды нет: Bot API не умеет отправлять звёзды пользователю,
бот может только принимать платежи.
"""

import html
import logging
import time

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)

import db
import dating_db
import economy
from config import config
from keyboards import BTN_PREMIUM, MAIN_MENU

logger = logging.getLogger(__name__)
router = Router(name="premium")

# Префикс payload, по которому отличаем оплату подписки от покупки монет
PAYLOAD_PREFIX = "premium"
RECOMMENDATION_SOURCE = "vipmail"


def pe(emoji_id: str, fallback: str) -> str:
    """Премиум-эмодзи по ID, с обычным эмодзи как запасным вариантом.

    Если ID не задан в .env, вернётся обычный эмодзи — список не поедет.
    """
    if emoji_id and str(emoji_id).isdigit():
        return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'
    return fallback


def perks_text() -> str:
    """Список привилегий с премиум-эмодзи из .env."""
    return (
        f"{pe(config.icon_perk_unlimited, '♾')} <b>Безлимит анкет</b> — "
        f"без дневного лимита в {config.daily_profile_limit}\n"
        f"{pe(config.icon_perk_back, '⬅️')} <b>Возврат к предыдущей анкете</b> — "
        f"передумал? верни и переоцени\n"
        f"{pe(config.icon_perk_boost, '⚡️')} <b>Буст каждый день</b> — раз в сутки "
        f"бесплатно поднимай анкету в начало ленты\n"
        f"{pe(config.icon_perk_write, '✉️')} <b>Пиши первым</b> — имя в анкете "
        f"становится ссылкой, можно написать не дожидаясь взаимной симпатии\n"
        "🔗 <b>Ссылки в анкете</b> — добавляй кликабельные ссылки в описание\n"
        f"{pe(config.icon_perk_nosub, '🚫')} <b>Без обязательных подписок</b>\n"
        f"{pe(config.icon_perk_badge, '⭐')} <b>Значок премиума</b> в анкете"
    )


# Оставлено для совместимости: часть кода зовёт PREMIUM_PERKS.format(limit=...)
class _Perks:
    def format(self, **kwargs) -> str:
        return perks_text()

    def __str__(self) -> str:
        return perks_text()


PREMIUM_PERKS = _Perks()


def premium_plans() -> list[tuple[int, int, str]]:
    """(дней, цена в звёздах, подпись)."""
    return [
        (7, config.premium_price_week, "Неделя"),
        (30, config.premium_price_month, "Месяц"),
    ]


def plan_discount(days: int) -> int:
    """Процент выгоды для тарифа. 0 — не показывать."""
    return config.premium_discount_month if days == 30 else 0


def plan_by_days(days: int) -> tuple[int, int, str] | None:
    for plan in premium_plans():
        if plan[0] == days:
            return plan
    return None


async def build_premium_text(user_id: int, *, until: int | None = None) -> str:
    if until is None:
        until = await economy.get_premium_until(user_id)
    active = until > int(time.time())

    if active:
        left = economy.format_premium_left(until)
        # У бессрочной подписки «осталось» звучит странно
        line = "<b>Бессрочная подписка</b>" if left == "бессрочно" else f"Осталось: <b>{left}</b>"
        head = f"⭐ <b>Премиум активен</b>\n{line}\n\n"
    else:
        head = (
            "⭐ <b>Премиум</b>\n\n"
            f"Без подписки можно смотреть {config.daily_profile_limit} анкет "
            "в сутки.\n\n"
        )

    text = head + "<b>Что даёт подписка:</b>\n" + perks_text()

    text += "\n\n<b>Тарифы:</b>\n"
    for days, price, label in premium_plans():
        discount = plan_discount(days)
        hint = f" <i>(-{discount}% Выгода)</i>" if discount else ""
        text += f"• {label} — {price} ⭐{hint}\n"

    text += "\n<i>Оплата проходит через Telegram Stars.</i>"
    return text


def premium_kb(active: bool, *, recommendation_message_id: int | None = None) -> InlineKeyboardMarkup:
    rows = []
    source = f":{RECOMMENDATION_SOURCE}:{recommendation_message_id}" if recommendation_message_id is not None else ""

    for days, price, label in premium_plans():
        prefix = "Продлить · " if active else ""
        discount = plan_discount(days)
        suffix = f" (-{discount}% Выгода)" if discount else ""
        btn = InlineKeyboardButton(
            text=f"{prefix}{label} — {price} ⭐{suffix}",
            callback_data=f"prem:buy:{days}{source}",
        )
        btn.style = "success"
        rows.append([btn])

    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text == BTN_PREMIUM)
@router.message(F.text == "⭐ Премиум")
@router.message(Command("premium"))
async def show_premium(message: Message) -> None:
    user_id = message.from_user.id
    await db.get_or_create_user(user_id, message.from_user.username)

    active = await economy.is_premium(user_id)
    await message.answer(
        await build_premium_text(user_id),
        reply_markup=premium_kb(active),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "prem:menu")
async def cb_premium_menu(callback: CallbackQuery) -> None:
    """Открывает премиум ОТДЕЛЬНЫМ сообщением.

    Именно новым, а не заменой текущего: кнопка «Купить премиум» стоит под
    анкетой и под сообщением об исчерпанном лимите — редактирование стирало
    бы их содержимое. Ведёт себя так же, как FAQ и «Правила».
    """
    await callback.answer()
    user_id = callback.from_user.id
    active = await economy.is_premium(user_id)

    await callback.message.answer(
        await build_premium_text(user_id),
        reply_markup=premium_kb(active),
        parse_mode="HTML",
    )


# ==========================================================================
# ПОКУПКА ПОДПИСКИ ЗА ЗВЁЗДЫ
# ==========================================================================

def _recommendation_message_id(value: str) -> int | None:
    if len(value) <= 19 and value.isascii() and value.isdecimal():
        message_id = int(value)
        if 0 < message_id <= 2**63 - 1:
            return message_id
    return None


@router.callback_query(F.data.startswith("prem:buy:"))
async def cb_buy_premium(callback: CallbackQuery) -> None:
    raw_days, _, source_data = callback.data.removeprefix("prem:buy:").partition(":")
    source, _, raw_message_id = source_data.partition(":")
    message_id = _recommendation_message_id(raw_message_id)
    valid_source = not source_data or (
        source == RECOMMENDATION_SOURCE and message_id is not None
    )
    plan = plan_by_days(int(raw_days)) if raw_days.isdecimal() and valid_source else None

    if plan is None:
        await callback.answer(
            "Нажми «ПОКАЗАТЬ» в рассылке, чтобы заново открыть тарифы."
            if source == RECOMMENDATION_SOURCE else "Тариф недоступен. Открой меню «Премиум».",
            show_alert=True,
        )
        return

    days, price, label = plan
    await callback.answer()

    try:
        await callback.message.delete()
    except Exception:
        pass

    # payload несёт срок подписки — по нему начисляем премиум после оплаты
    payload = f"{PAYLOAD_PREFIX}_{days}_{callback.from_user.id}_{int(time.time())}"
    if source:
        payload += f"_{source}"
    if message_id is not None:
        payload += f"_{message_id}"

    await callback.message.answer_invoice(
        title=f"Премиум — {label.lower()}",
        description=(
            f"Премиум на {label.lower()}: безлимит анкет, буст в ленте, "
            "видно всех, кто лайкнул."
        ),
        payload=payload,
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=f"Премиум — {label.lower()}", amount=price)],
        start_parameter="premium",
    )


@router.pre_checkout_query(F.invoice_payload.startswith(f"{PAYLOAD_PREFIX}_"))
async def premium_pre_checkout(query: PreCheckoutQuery) -> None:
    parts = query.invoice_payload.split("_")
    source = parts[4:]
    message_id = _recommendation_message_id(source[-1]) if len(source) == 2 else None
    valid_source = not source or (
        len(source) == 2 and source[0] == RECOMMENDATION_SOURCE and message_id is not None
    )
    plan = plan_by_days(int(parts[1])) if len(parts) >= 4 and valid_source and parts[1].isdecimal() else None
    if (
        plan is not None
        and parts[2] == str(query.from_user.id)
        and query.currency == "XTR"
        and query.total_amount == plan[1]
    ):
        if message_id is not None:
            from handlers.premium_broadcast import pick_recommendation

            until, opened = await dating_db.vipmail_access(query.from_user.id, message_id)
            if opened or until > int(time.time()):
                error = (
                    "Анкета из этой рассылки уже открыта." if opened
                    else "Premium уже активен. Нажми «ПОКАЗАТЬ» в рассылке."
                )
                await query.answer(ok=False, error_message=error)
                return
            if not await pick_recommendation(query.from_user.id):
                await query.answer(ok=False, error_message="Сейчас подходящих анкет нет. Попробуй позже.")
                return
        await query.answer(ok=True)
        return

    await query.answer(
        ok=False,
        error_message=(
            "Счёт устарел. Нажми «ПОКАЗАТЬ» в рассылке и выбери тариф заново."
            if source[:1] == [RECOMMENDATION_SOURCE]
            else "Счёт устарел. Открой «Премиум» и выбери тариф заново."
        ),
    )


@router.message(
    F.successful_payment,
    F.successful_payment.invoice_payload.startswith(PAYLOAD_PREFIX),
)
async def premium_paid(message: Message, state: FSMContext, bot: Bot) -> None:
    """Начисляет подписку после оплаты.

    Порядок роутеров в main.py защищает оплату от перехвата мастером анкеты
    и общим обработчиком покупок монет.
    """
    payment = message.successful_payment
    parts = payment.invoice_payload.split("_")
    days = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 30

    buyer = message.from_user
    await db.get_or_create_user(buyer.id, buyer.username)
    until = await economy.grant_premium(buyer.id, days, charge_id=payment.telegram_payment_charge_id)
    if not until:
        return

    await message.answer(
        "⭐ <b>Премиум активирован!</b>\n\n"
        f"Действует: <b>{economy.format_premium_left(until)}</b>\n\n"
        + perks_text(),
        reply_markup=MAIN_MENU,
        parse_mode="HTML",
    )
    if parts[4:5] == [RECOMMENDATION_SOURCE]:
        from handlers.premium_broadcast import reveal_recommendation

        broadcast_message_id = _recommendation_message_id(parts[5]) if len(parts) == 6 else None
        await reveal_recommendation(message, state, bot, buyer.id, broadcast_message_id or message.message_id)


# ==========================================================================
# АДМИНСКОЕ
# ==========================================================================

# ==========================================================================
# БУСТ АНКЕТЫ
# ==========================================================================

BOOST_PAYLOAD = "boost"


def boost_kb(free: bool, price: int) -> InlineKeyboardMarkup:
    """Кнопка активации: бесплатно (премиум) или за звёзды."""
    if free:
        btn = InlineKeyboardButton(
            text="⚡️ Включить бесплатно", callback_data="boost:free"
        )
    else:
        btn = InlineKeyboardButton(
            text=f"⚡️ Включить за {price} ⭐", callback_data="boost:buy"
        )
    btn.style = "success"
    if config.icon_boost:
        btn.icon_custom_emoji_id = config.icon_boost

    rows = [[btn]]
    if not free:
        rows.append([
            InlineKeyboardButton(
                text="⭐ Премиум — буст каждый день", callback_data="prem:menu"
            )
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def build_boost_text(user_id: int) -> str:
    minutes = config.boost_minutes
    until, _ = await economy.get_boost(user_id)
    now = int(time.time())

    if until > now:
        position = await economy.boost_position(user_id)
        place = "первом" if position == 1 else f"{position}-м"
        return (
            f"⚡️ <b>Буст активен</b>\n\n"
            f"Твоя анкета сейчас на <b>{place} месте</b> в ленте.\n"
            f"Осталось: <b>{economy.format_boost_left(until)}</b>\n\n"
            f"<i>Если после тебя буст включит кто-то ещё, он встанет выше, "
            f"а ты сдвинешься на строчку вниз.</i>"
        )

    active = await economy.active_boosts()
    text = (
        f"⚡️ <b>Буст анкеты</b>\n\n"
        f"На <b>{minutes} минут</b> твоя анкета поднимается в самое начало "
        f"ленты — её увидят первой все, кто зайдёт смотреть анкеты.\n\n"
        f"<b>Как это работает:</b>\n"
        f"• включил буст — встал первым;\n"
        f"• кто-то включил после тебя — он первый, ты второй;\n"
        f"• чем свежее буст, тем выше место.\n\n"
    )
    if active:
        text += f"Сейчас забустено анкет: <b>{active}</b>\n\n"

    if await economy.is_premium(user_id):
        if await economy.can_free_boost(user_id):
            text += "<i>С премиумом один буст в сутки — бесплатно.</i>"
        else:
            text += (
                "<i>Бесплатный буст на сегодня уже использован. "
                "Следующий — завтра, или купи разовый.</i>"
            )
    else:
        text += (
            f"<i>Разовый буст — {config.boost_price_stars} ⭐. "
            f"С премиумом один буст в сутки бесплатно.</i>"
        )

    return text


@router.message(Command("boost"))
async def cmd_boost(message: Message) -> None:
    user_id = message.from_user.id
    free = await economy.can_free_boost(user_id)
    await message.answer(
        await build_boost_text(user_id),
        reply_markup=boost_kb(free, config.boost_price_stars),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "boost:menu")
async def cb_boost_menu(callback: CallbackQuery) -> None:
    """Открывает буст новым сообщением, как FAQ и премиум."""
    await callback.answer()
    user_id = callback.from_user.id
    free = await economy.can_free_boost(user_id)
    await callback.message.answer(
        await build_boost_text(user_id),
        reply_markup=boost_kb(free, config.boost_price_stars),
        parse_mode="HTML",
    )


async def _boost_done(bot: Bot, chat_id: int, user_id: int, until: int, position: int) -> None:
    place = "первом" if position == 1 else f"{position}-м"
    await bot.send_message(
        chat_id,
        f"⚡️ <b>Буст включён!</b>\n\n"
        f"Анкета на <b>{place} месте</b> в ленте, "
        f"осталось {economy.format_boost_left(until)}.\n\n"
        f"<i>Самое время быть онлайн — симпатии приходят сразу.</i>",
        parse_mode="HTML",
    )


@router.callback_query(F.data == "boost:free")
async def cb_boost_free(callback: CallbackQuery, bot: Bot) -> None:
    user_id = callback.from_user.id

    result = await economy.use_free_boost(user_id)
    if result is None:
        await callback.answer(
            "Бесплатный буст на сегодня уже использован.", show_alert=True
        )
        return

    until, position = result
    await callback.answer("Буст включён!")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await _boost_done(bot, callback.message.chat.id, user_id, until, position)


@router.callback_query(F.data == "boost:buy")
async def cb_boost_buy(callback: CallbackQuery) -> None:
    await callback.answer()
    try:
        await callback.message.delete()
    except Exception:
        pass

    payload = f"{BOOST_PAYLOAD}_{callback.from_user.id}_{int(time.time())}"

    await callback.message.answer_invoice(
        title=f"Буст анкеты — {config.boost_minutes} мин",
        description=(
            f"Анкета поднимается в начало ленты на {config.boost_minutes} минут. "
            "Её увидят первой все, кто зайдёт смотреть анкеты."
        ),
        payload=payload,
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label="Буст анкеты", amount=config.boost_price_stars)],
        start_parameter="boost",
    )


@router.message(
    F.successful_payment,
    F.successful_payment.invoice_payload.startswith(BOOST_PAYLOAD),
)
async def boost_paid(message: Message, bot: Bot) -> None:
    """Включает буст после оплаты.

    Обработчик стоит раньше общего платёжного из handlers/shop.py — иначе
    оплата буста превратилась бы в начисление монет.
    """
    until, position = await economy.activate_boost(message.from_user.id)
    await _boost_done(
        bot, message.chat.id, message.from_user.id, until, position
    )


# Выдача премиума вручную живёт в handlers/admin.py — там же, где остальные
# админские команды: /givepremium, /delpremium, /premiums


# ==========================================================================
# СНЯТИЕ БЛОКИРОВКИ ЗА ЗВЁЗДЫ
# ==========================================================================

UNBAN_PAYLOAD = "unban"


def ban_notice_text(reason: str | None) -> str:
    """Текст сообщения о блокировке. Един для админской команды и middleware."""
    text = "🚫 <b>Доступ к боту закрыт</b>\n\n"
    if reason:
        text += f"Причина: {html.escape(reason)}\n\n"
    if config.support_username:
        text += (
            "Если вы не согласны с решением, обратитесь в поддержку: "
            f"{html.escape(config.support_username)}"
        )
    return text


def ban_notice_kb() -> InlineKeyboardMarkup | None:
    """Кнопка «Снять блокировку». None — покупка выключена в настройках."""
    if config.unban_price_stars <= 0:
        return None

    btn = InlineKeyboardButton(
        text=f"Снять блокировку — {config.unban_price_stars} ⭐",
        callback_data="unban:buy",
    )
    btn.style = "success"
    if config.icon_perk_badge:
        btn.icon_custom_emoji_id = config.icon_perk_badge

    return InlineKeyboardMarkup(inline_keyboard=[[btn]])


@router.callback_query(F.data == "unban:buy")
async def cb_unban_buy(callback: CallbackQuery) -> None:
    """Счёт на снятие блокировки.

    Колбэк специально разрешён в BanMiddleware — иначе заблокированный
    не смог бы дойти до оплаты.
    """
    if config.unban_price_stars <= 0:
        await callback.answer("Снятие блокировки недоступно", show_alert=True)
        return

    if not await db.is_banned(callback.from_user.id):
        await callback.answer("Блокировки нет — можешь пользоваться ботом", show_alert=True)
        return

    await callback.answer()

    payload = f"{UNBAN_PAYLOAD}_{callback.from_user.id}_{int(time.time())}"

    await callback.message.answer_invoice(
        title="Снятие блокировки",
        description=(
            "Разблокировка доступа к боту. Учти: правила остаются в силе, "
            "за повторное нарушение блокировка вернётся."
        ),
        payload=payload,
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(
            label="Снятие блокировки", amount=config.unban_price_stars
        )],
        start_parameter="unban",
    )


@router.message(
    F.successful_payment,
    F.successful_payment.invoice_payload.startswith(UNBAN_PAYLOAD),
)
async def unban_paid(message: Message) -> None:
    """Снимает блокировку после оплаты.

    Идёт раньше общего обработчика платежей из handlers/shop.py — иначе
    оплата разблокировки превратилась бы в начисление монет.
    """
    import dating_db

    user_id = message.from_user.id

    await db.set_banned(user_id, False)
    await dating_db.set_ban_reason(user_id, None)
    # Возвращаем анкету в ленту: бан её скрыл
    await dating_db.set_active(user_id, True)

    logger.info("Пользователь %s снял блокировку за звёзды", user_id)

    await message.answer(
        "✅ <b>Профиль успешно разблокирован!</b>\n\n"
        "Можете продолжать пользоваться ботом.\n\n"
        "<i>Правила остаются прежними: кружок с лицом, без рекламы "
        "и содержимого 18+. За повторное нарушение блокировка вернётся.</i>",
        reply_markup=MAIN_MENU,
        parse_mode="HTML",
    )
