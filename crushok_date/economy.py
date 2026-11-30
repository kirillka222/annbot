"""
economy.py — монеты, премиум, дневные лимиты, подарки и обмен на звёзды.

Как устроена экономика
----------------------
    звёзды  →  монеты  →  премиум / подарок другому  →  обратно в звёзды

  1. Пользователь покупает монеты за Telegram Stars (handlers/shop.py).
  2. Монеты тратит на премиум или дарит другому через кнопку «Порадовать».
  3. Кто получил подарки, может обменять монеты обратно на звёзды.

⚠️ ВАЖНО ПРО ОБМЕН. Bot API не умеет отправлять звёзды пользователю: бот может
только принимать платежи. Поэтому обмен сделан как ЗАЯВКА — монеты сразу
списываются и замораживаются, админ получает уведомление с кнопками и
переводит звёзды вручную (подарком). Если админ отклоняет заявку, монеты
возвращаются автоматически.
"""

import logging
import time

import aiosqlite

from config import config

logger = logging.getLogger(__name__)

DAY = 86400


ECONOMY_SCHEMA = """
-- Сколько анкет пользователь посмотрел за конкретные сутки (дневной лимит)
CREATE TABLE IF NOT EXISTS dating_daily (
    user_id  INTEGER NOT NULL,
    day      INTEGER NOT NULL,
    shown    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, day)
);
CREATE TABLE IF NOT EXISTS premium_payments (
    charge_id TEXT PRIMARY KEY NOT NULL
);
"""

USER_COLUMNS = [
    ("premium_until", "ALTER TABLE users ADD COLUMN premium_until INTEGER NOT NULL DEFAULT 0"),
    # Флаг «бесплатный премиум за задания уже получен». Выдаётся один раз
    # за всё время, поэтому хранится отдельно от срока подписки.
    ("tasks_reward_claimed",
     "ALTER TABLE users ADD COLUMN tasks_reward_claimed INTEGER NOT NULL DEFAULT 0"),
    # Буст анкеты: до какого времени активен и когда включён.
    # Время включения нужно для порядка в топе - кто позже, тот выше.
    ("boost_until", "ALTER TABLE users ADD COLUMN boost_until INTEGER NOT NULL DEFAULT 0"),
    ("boost_started_at",
     "ALTER TABLE users ADD COLUMN boost_started_at INTEGER NOT NULL DEFAULT 0"),
    # День последнего бесплатного буста (для премиум-лимита раз в сутки)
    ("boost_free_day", "ALTER TABLE users ADD COLUMN boost_free_day INTEGER NOT NULL DEFAULT 0"),
]


async def init_economy_db() -> None:
    """Создаёт таблицы экономики и колонку premium_until."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.executescript(ECONOMY_SCHEMA)

        cur = await conn.execute("PRAGMA table_info(users)")
        existing = {row[1] for row in await cur.fetchall()}

        for column, sql in USER_COLUMNS:
            if column in existing:
                continue
            try:
                await conn.execute(sql)
                logger.info("Миграция: в users добавлена колонка %s", column)
            except Exception as e:
                logger.debug("Миграция %s пропущена: %s", column, e)

        await conn.commit()

    logger.info("✅ База экономики инициализирована")


# ==========================================================================
# ПРЕМИУМ
# ==========================================================================

async def get_premium_until(user_id: int) -> int:
    """Timestamp окончания премиума (0 — премиума нет)."""
    async with aiosqlite.connect(config.db_path) as conn:
        try:
            cur = await conn.execute(
                "SELECT premium_until FROM users WHERE user_id = ?", (user_id,)
            )
        except Exception:
            return 0
        row = await cur.fetchone()
        return row[0] if row and row[0] else 0


async def is_premium(user_id: int) -> bool:
    return await get_premium_until(user_id) > int(time.time())


async def extend_premium(conn: aiosqlite.Connection, user_id: int, days: int, now: int) -> None:
    """Продлевает премиум в транзакции вызывающего кода."""
    await conn.execute(
        "UPDATE users SET premium_until = MAX(COALESCE(premium_until, 0), ?) + ? WHERE user_id = ?",
        (now, days * DAY, user_id),
    )


async def grant_premium(user_id: int, days: int, *, charge_id: str | None = None) -> int:
    """Выдаёт или продлевает премиум. Возвращает 0 для уже обработанной оплаты."""
    now = int(time.time())
    async with aiosqlite.connect(config.db_path) as conn:
        if charge_id is not None:
            payment = await conn.execute(
                "INSERT INTO premium_payments (charge_id) VALUES (?) ON CONFLICT(charge_id) DO NOTHING",
                (charge_id,),
            )
            if not payment.rowcount:
                return 0
        await extend_premium(conn, user_id, days, now)
        cur = await conn.execute("SELECT premium_until FROM users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        await conn.commit()

    return row[0] if row else now + days * DAY


async def revoke_premium(user_id: int) -> None:
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            "UPDATE users SET premium_until = 0 WHERE user_id = ?", (user_id,)
        )
        await conn.commit()


async def has_claimed_tasks_reward(user_id: int) -> bool:
    """Получал ли пользователь бесплатный премиум за задания."""
    async with aiosqlite.connect(config.db_path) as conn:
        try:
            cur = await conn.execute(
                "SELECT tasks_reward_claimed FROM users WHERE user_id = ?", (user_id,)
            )
        except Exception:
            return False
        row = await cur.fetchone()
        return bool(row and row[0])


async def claim_tasks_reward(user_id: int, checked_at: int) -> int | None:
    """Выдаёт сутки VIP после подтверждения подписки и актуальной проверки био."""
    now = int(time.time())
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            """
            UPDATE users
            SET tasks_reward_claimed = 1,
                premium_until = MAX(COALESCE(premium_until, 0), ?) + ?
            WHERE user_id = ? AND COALESCE(tasks_reward_claimed, 0) = 0 AND banned = 0
              AND EXISTS (
                SELECT 1 FROM ref_bio_checks WHERE user_id = users.user_id
                  AND found = 1 AND checked_at = ? AND present_since <= ?
              )
            """,
            (now, DAY, user_id, checked_at, checked_at - DAY),
        )
        if not cur.rowcount:
            return None
        cur = await conn.execute("SELECT premium_until FROM users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        await conn.commit()
        return row[0]


# Всё, что дальше этого срока, считаем бессрочной подпиской
LIFETIME_THRESHOLD = 3650 * DAY


def format_premium_left(until: int) -> str:
    """«3 дня 4 часа» до конца премиума.

    Бессрочная подписка выдаётся на 100 лет вперёд, поэтому такие сроки
    показываем словом, а не «36500 дн.».
    """
    left = until - int(time.time())
    if left <= 0:
        return "истёк"
    if left > LIFETIME_THRESHOLD:
        return "бессрочно"
    days, rest = divmod(left, DAY)
    hours = rest // 3600
    if days:
        return f"{days} дн. {hours} ч."
    if hours:
        return f"{hours} ч."
    return f"{max(1, left // 60)} мин."


# ==========================================================================
# БУСТ АНКЕТЫ
# ==========================================================================
#
# Как работает: на config.boost_minutes анкета поднимается в самое начало
# ленты. Если после тебя буст включил кто-то ещё, он встаёт первым, а ты
# сдвигаешься на вторую позицию - порядок по времени включения, новые выше.
#
# Почему не «показывать чаще»: анкету и так не показывают дважды одному
# человеку (dating_seen), поэтому повышенная частота ничего бы не дала.
# А место в начале очереди даёт реальный прирост просмотров.


async def get_boost(user_id: int) -> tuple[int, int]:
    """(до какого времени активен буст, когда включён). (0, 0) — буста нет."""
    async with aiosqlite.connect(config.db_path) as conn:
        try:
            cur = await conn.execute(
                "SELECT COALESCE(boost_until, 0), COALESCE(boost_started_at, 0) "
                "FROM users WHERE user_id = ?",
                (user_id,),
            )
        except Exception:
            return 0, 0
        row = await cur.fetchone()
        return (row[0], row[1]) if row else (0, 0)


async def is_boosted(user_id: int) -> bool:
    until, _ = await get_boost(user_id)
    return until > int(time.time())


def format_boost_left(until: int) -> str:
    """«24 мин» до конца буста."""
    left = until - int(time.time())
    if left <= 0:
        return "истёк"
    if left >= 3600:
        return f"{left // 3600} ч. {left % 3600 // 60} мин"
    return f"{max(1, left // 60)} мин"


async def boost_position(user_id: int) -> int:
    """Какое место в топе занимает анкета сейчас (1 — первое).

    Считаем, сколько бустов включили ПОСЛЕ нашего и они ещё активны.
    """
    until, started = await get_boost(user_id)
    now = int(time.time())
    if until <= now:
        return 0

    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM users "
            " WHERE COALESCE(boost_until, 0) > ? AND COALESCE(boost_started_at, 0) > ?",
            (now, started),
        )
        row = await cur.fetchone()
        return (row[0] if row else 0) + 1


async def active_boosts() -> int:
    """Сколько анкет сейчас забустено."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM users WHERE COALESCE(boost_until, 0) > ?",
            (int(time.time()),),
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def activate_boost(user_id: int, minutes: int | None = None) -> tuple[int, int]:
    """Включает буст. Возвращает (до какого времени, место в топе).

    Повторное включение не складывается, а начинает отсчёт заново — и заодно
    поднимает анкету обратно на первое место: время включения обновляется.
    """
    minutes = minutes or config.boost_minutes
    now = int(time.time())
    until = now + minutes * 60

    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            "UPDATE users SET boost_until = ?, boost_started_at = ? WHERE user_id = ?",
            (until, now, user_id),
        )
        await conn.commit()

    return until, await boost_position(user_id)


async def can_free_boost(user_id: int) -> bool:
    """Доступен ли бесплатный буст (премиум, не больше раза в сутки)."""
    if not await is_premium(user_id):
        return False

    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COALESCE(boost_free_day, 0) FROM users WHERE user_id = ?",
            (user_id,),
        )
        row = await cur.fetchone()
        return (row[0] if row else 0) != _today()


async def use_free_boost(user_id: int) -> tuple[int, int] | None:
    """Тратит бесплатный буст премиума. None — сегодня уже использован.

    Отметка дня ставится одним UPDATE с условием: двойное нажатие кнопки
    не даст два буста.
    """
    if not await is_premium(user_id):
        return None

    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "UPDATE users SET boost_free_day = ? "
            " WHERE user_id = ? AND COALESCE(boost_free_day, 0) != ?",
            (_today(), user_id, _today()),
        )
        if not cur.rowcount:
            await conn.rollback()
            return None
        await conn.commit()

    return await activate_boost(user_id)


# ==========================================================================
# ДНЕВНОЙ ЛИМИТ АНКЕТ
# ==========================================================================

def _today() -> int:
    return int(time.time()) // DAY


async def daily_shown(user_id: int) -> int:
    """Сколько анкет показано сегодня."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT shown FROM dating_daily WHERE user_id = ? AND day = ?",
            (user_id, _today()),
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def daily_left(user_id: int) -> int | None:
    """Сколько анкет осталось сегодня. None — безлимит (премиум)."""
    async with aiosqlite.connect(config.db_path) as conn:
        row = await (await conn.execute("SELECT COALESCE(u.premium_until,0),COALESCE(d.shown,0) FROM users u LEFT JOIN dating_daily d ON d.user_id=u.user_id AND d.day=? WHERE u.user_id=?", (_today(),user_id))).fetchone()
    if row and row[0] > int(time.time()):
        return None
    return max(0, config.daily_profile_limit - (row[1] if row else 0))


async def register_shown(user_id: int) -> None:
    """Отмечает показ анкеты в дневном счётчике."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            """
            INSERT INTO dating_daily (user_id, day, shown) VALUES (?, ?, 1)
            ON CONFLICT(user_id, day) DO UPDATE SET shown = shown + 1
            """,
            (user_id, _today()),
        )
        await conn.commit()


async def reset_daily(user_id: int) -> None:
    """Сбрасывает дневной лимит (например, вручную админом)."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            "DELETE FROM dating_daily WHERE user_id = ? AND day = ?",
            (user_id, _today()),
        )
        await conn.commit()


def seconds_to_midnight() -> int:
    """Сколько секунд до обнуления лимита."""
    return DAY - int(time.time()) % DAY


async def economy_stats() -> dict:
    async with aiosqlite.connect(config.db_path) as conn:
        async def scalar(sql: str, args: tuple = ()) -> int:
            cur = await conn.execute(sql, args)
            row = await cur.fetchone()
            return (row[0] or 0) if row else 0

        return {
            "premium": await scalar(
                "SELECT COUNT(*) FROM users WHERE premium_until > ?",
                (int(time.time()),),
            ),
            "coins_total": await scalar("SELECT SUM(coins) FROM users"),
            "boosts_active": await scalar(
                "SELECT COUNT(*) FROM users WHERE COALESCE(boost_until, 0) > ?",
                (int(time.time()),),
            ),
        }
