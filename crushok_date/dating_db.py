"""
dating_db.py — база анкет с фото или кружком, оценок и симпатий.

Модуль работает с тем же файлом базы, что и db.py (config.db_path), но держит
свои таблицы и миграции отдельно, чтобы не ломать существующую логику бота.

Инициализация вызывается из main.py сразу после db.init_db().
"""

import logging
import time

import aiosqlite

from config import config

logger = logging.getLogger(__name__)

# ==========================================================================
# СХЕМА
# ==========================================================================

DATING_SCHEMA = """
-- Кого пользователь уже видел в ленте знакомств (лайк / дизлайк / скип)
CREATE TABLE IF NOT EXISTS dating_seen (
    viewer_id   INTEGER NOT NULL,
    target_id   INTEGER NOT NULL,
    action      TEXT    NOT NULL DEFAULT 'skip',
    created_at  INTEGER NOT NULL,
    PRIMARY KEY (viewer_id, target_id)
);

-- Лайки. seen = 1, если получатель уже посмотрел этот лайк.
CREATE TABLE IF NOT EXISTS dating_likes (
    from_id     INTEGER NOT NULL,
    to_id       INTEGER NOT NULL,
    message     TEXT,
    seen        INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL,
    PRIMARY KEY (from_id, to_id)
);

-- Сообщения, отправленные вместе с лайком.
-- Отдельная таблица нужна, чтобы «вернуться к анкете» не обнуляло факт
-- отправки: оценку поменять можно, а написать второй раз - нет.
CREATE TABLE IF NOT EXISTS dating_messages (
    from_id     INTEGER NOT NULL,
    to_id       INTEGER NOT NULL,
    message     TEXT    NOT NULL,
    created_at  INTEGER NOT NULL,
    PRIMARY KEY (from_id, to_id)
);

-- Взаимные симпатии
CREATE TABLE IF NOT EXISTS dating_matches (
    a_id        INTEGER NOT NULL,
    b_id        INTEGER NOT NULL,
    created_at  INTEGER NOT NULL,
    seen_a      INTEGER NOT NULL DEFAULT 0,
    seen_b      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (a_id, b_id)
);

-- Жалобы на анкеты
CREATE TABLE IF NOT EXISTS dating_complaints (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    from_id     INTEGER NOT NULL,
    to_id       INTEGER NOT NULL,
    reason      TEXT,
    created_at  INTEGER NOT NULL
);

-- Кому уже выдали приз за неделю: защита от повторной выдачи
CREATE TABLE IF NOT EXISTS top_awards (
    season     INTEGER NOT NULL,
    place      INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    days       INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (season, place)
);

CREATE TABLE IF NOT EXISTS circle_source_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    source TEXT NOT NULL CHECK(source IN ('native', 'gallery')),
    flow TEXT NOT NULL CHECK(flow IN ('registration', 'edit')),
    stage TEXT NOT NULL CHECK(stage IN ('attempt','confirmed')),
    gender TEXT,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_circle_source_events_user ON circle_source_events(user_id);
CREATE INDEX IF NOT EXISTS idx_dating_likes_to ON dating_likes (to_id, seen);
CREATE INDEX IF NOT EXISTS idx_dating_seen_viewer ON dating_seen (viewer_id);
"""

# Копии закреплённых анкет хранятся независимо от исходной анкеты.
ONBOARDING_PINS_SCHEMA = """
CREATE TABLE IF NOT EXISTS onboarding_pins (
    slot           INTEGER PRIMARY KEY,  -- порядковый номер показа: 0, 1, ...
    source_user_id INTEGER NOT NULL,     -- у кого скопировали, для справки
    name           TEXT NOT NULL,
    age            INTEGER,
    gender         TEXT,
    bio            TEXT,
    video_note_id  TEXT,
    dating_photo_id TEXT,
    pinned_at      INTEGER NOT NULL
);
"""

# Колонки, которые дополняют существующую таблицу users
USER_COLUMNS = [
    ("city", "ALTER TABLE users ADD COLUMN city TEXT"),
    ("looking_for", "ALTER TABLE users ADD COLUMN looking_for TEXT DEFAULT 'any'"),
    ("video_note_id", "ALTER TABLE users ADD COLUMN video_note_id TEXT"),
    ("dating_photo_id", "ALTER TABLE users ADD COLUMN dating_photo_id TEXT"),
    ("is_active", "ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1"),
    ("anketa_done", "ALTER TABLE users ADD COLUMN anketa_done INTEGER NOT NULL DEFAULT 0"),
    ("last_active", "ALTER TABLE users ADD COLUMN last_active INTEGER"),
    # Статус модерации: pending / approved / rejected.
    # Для уже существующих анкет ставим approved, чтобы миграция не отправила
    # всю базу в очередь на проверку.
    ("moderation", "ALTER TABLE users ADD COLUMN moderation TEXT DEFAULT 'approved'"),
    ("moderation_revision", "ALTER TABLE users ADD COLUMN moderation_revision INTEGER NOT NULL DEFAULT 0"),
    ("moderated_at", "ALTER TABLE users ADD COLUMN moderated_at INTEGER"),
    ("reject_reason", "ALTER TABLE users ADD COLUMN reject_reason TEXT"),
    # Когда пользователю в последний раз напоминали о непросмотренных лайках
    ("likes_notified_at",
     "ALTER TABLE users ADD COLUMN likes_notified_at INTEGER NOT NULL DEFAULT 0"),
    # Когда пользователю в последний раз отправляли зазывающее сообщение
    ("teaser_notified_at",
     "ALTER TABLE users ADD COLUMN teaser_notified_at INTEGER NOT NULL DEFAULT 0"),
    # Причина блокировки: показывается пользователю при попытке зайти
    ("ban_reason", "ALTER TABLE users ADD COLUMN ban_reason TEXT"),
]

# Статусы модерации
MOD_PENDING = "pending"
MOD_APPROVED = "approved"
MOD_REJECTED = "rejected"


# Колонки dating_matches для баз, созданных до появления отметок просмотра.
# seen_a относится к a_id, seen_b — к b_id (id хранятся отсортированными).
MATCH_COLUMNS = [
    ("seen_a", "ALTER TABLE dating_matches ADD COLUMN seen_a INTEGER NOT NULL DEFAULT 0"),
    ("seen_b", "ALTER TABLE dating_matches ADD COLUMN seen_b INTEGER NOT NULL DEFAULT 0"),
]


async def init_dating_db() -> None:
    """Создаёт таблицы знакомств и добавляет недостающие колонки в users."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.executescript(DATING_SCHEMA)
        await conn.execute(ONBOARDING_PINS_SCHEMA)
        cur = await conn.execute("PRAGMA table_info(onboarding_pins)")
        if "dating_photo_id" not in {row[1] for row in await cur.fetchall()}:
            await conn.execute("BEGIN")
            await conn.execute("ALTER TABLE onboarding_pins RENAME TO onboarding_pins_legacy")
            await conn.execute(ONBOARDING_PINS_SCHEMA)
            await conn.execute(
                """
                INSERT INTO onboarding_pins
                    (slot, source_user_id, name, age, gender, bio, video_note_id, pinned_at)
                SELECT slot, source_user_id, name, age, gender, bio, video_note_id, pinned_at
                FROM onboarding_pins_legacy
                """
            )
            await conn.execute("DROP TABLE onboarding_pins_legacy")

        cur = await conn.execute("PRAGMA table_info(dating_matches)")
        existing_match = {row[1] for row in await cur.fetchall()}
        for column, sql in MATCH_COLUMNS:
            if column in existing_match:
                continue
            try:
                await conn.execute(sql)
                logger.info("Миграция: в dating_matches добавлена колонка %s", column)
            except Exception as e:
                logger.debug("Миграция %s пропущена: %s", column, e)

        cur = await conn.execute("PRAGMA table_info(users)")
        existing = {row[1] for row in await cur.fetchall()}

        for column, sql in USER_COLUMNS:
            if column in existing:
                continue
            try:
                await conn.execute(sql)
                logger.info("Миграция: в users добавлена колонка %s", column)
            except Exception as e:  # колонка уже есть / гонка миграций
                logger.debug("Миграция %s пропущена: %s", column, e)

        await conn.execute("CREATE INDEX IF NOT EXISTS idx_users_dating_feed ON users(gender, is_active, anketa_done, banned)")
        await conn.execute(
            "UPDATE users SET anketa_done = 0 WHERE video_note_id IS NULL AND dating_photo_id IS NULL"
        )
        await conn.commit()

    logger.info("✅ База знакомств инициализирована")


# ==========================================================================
# АНКЕТА
# ==========================================================================

PROFILE_FIELDS = ("name", "age", "gender", "looking_for", "city", "bio", "video_note_id", "dating_photo_id")


def has_profile_media(profile: dict | None) -> bool:
    return bool(profile and (profile.get("video_note_id") or profile.get("dating_photo_id")))


async def get_profile(user_id: int) -> dict | None:
    """Возвращает анкету пользователя (или None, если пользователя нет в базе)."""
    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT user_id, username, name, age, gender, looking_for, city, bio,
                   video_note_id, dating_photo_id, is_active, anketa_done, banned, priority,
                   COALESCE(premium_until, 0) AS premium_until,
                   COALESCE(moderation, 'approved') AS moderation, reject_reason
            FROM users WHERE user_id = ?
            """,
            (user_id,),
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def save_profile(
    user_id: int,
    name: str,
    age: int,
    gender: str,
    looking_for: str,
    bio: str | None,
    video_note_id: str | None = None,
    *,
    dating_photo_id: str | None = None,
) -> None:
    """Сохраняет анкету целиком и отправляет её на модерацию.

    Анкета сразу помечается pending: в ленту она попадёт только после того,
    как админ одобрит её через /moderation. Если модерация выключена в
    настройках, ставим approved сразу.

    Города в анкете сейчас нет. Колонка city оставлена (и очищается при
    сохранении), чтобы вернуть город без миграции базы.
    """
    if bool(video_note_id) == bool(dating_photo_id):
        raise ValueError("У анкеты должен быть один кружок или одно фото")
    status = MOD_PENDING if config.moderation_enabled else MOD_APPROVED

    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            """
            UPDATE users
               SET name = ?, age = ?, gender = ?, looking_for = ?, city = NULL,
                   bio = ?, video_note_id = ?, dating_photo_id = ?, anketa_done = 1, is_active = 1,
                   last_active = ?, moderation = ?, moderated_at = NULL,
                   moderation_revision = moderation_revision + 1,
                   reject_reason = NULL
             WHERE user_id = ?
            """,
            (
                name, age, gender, looking_for, bio, video_note_id, dating_photo_id,
                int(time.time()), status, user_id,
            ),
        )
        await conn.commit()


async def update_field(user_id: int, field: str, value) -> None:
    """Точечно обновляет одно поле анкеты (используется при редактировании)."""
    if field not in PROFILE_FIELDS + ("is_active",):
        raise ValueError(f"Недопустимое поле анкеты: {field}")
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            f"UPDATE users SET {field} = ? WHERE user_id = ?", (value, user_id)
        )
        await conn.commit()


async def reset_reactions(user_id: int) -> dict:
    """Обнуляет все реакции на анкету: смена кружка — новый старт.

    Сбрасывается всё, что накопила СТАРАЯ анкета:
      * dating_seen    — кто её видел (в ленте появится заново для всех)
      * dating_likes   — входящие и исходящие лайки/дизлайки
      * dating_messages — сообщения, отправленные вместе с лайком
      * dating_matches — взаимные симпатии на эту анкету (разрываются)

    Место в недельном топе отдельно обнулять не нужно: top_by_likes()
    считает его прямо из dating_likes, так что после очистки лайков
    пользователь пропадает из топа сам собой.

    Возвращает статистику удалённого — показать человеку, что именно
    сброшено, а не просто сказать «готово».
    """
    async with aiosqlite.connect(config.db_path) as conn:
        stats: dict[str, int] = {}

        cur = await conn.execute(
            "DELETE FROM dating_seen WHERE viewer_id = ? OR target_id = ?",
            (user_id, user_id),
        )
        stats["seen"] = cur.rowcount or 0

        cur = await conn.execute(
            "DELETE FROM dating_likes WHERE from_id = ? OR to_id = ?",
            (user_id, user_id),
        )
        stats["likes"] = cur.rowcount or 0

        cur = await conn.execute(
            "DELETE FROM dating_messages WHERE from_id = ? OR to_id = ?",
            (user_id, user_id),
        )

        cur = await conn.execute(
            "DELETE FROM dating_matches WHERE a_id = ? OR b_id = ?",
            (user_id, user_id),
        )
        stats["matches"] = cur.rowcount or 0

        await conn.commit()

        return stats


async def set_circle(user_id: int, video_note_id: str) -> None:
    """Перезаписывает кружок анкеты."""
    await replace_circle(user_id, video_note_id)


async def replace_circle(user_id: int, file_id: str) -> None:
    await replace_profile_media(user_id, video_note_id=file_id)


async def replace_profile_media(
    user_id: int, *, video_note_id: str | None = None, dating_photo_id: str | None = None
) -> bool:
    if bool(video_note_id) == bool(dating_photo_id):
        raise ValueError("У анкеты должен быть один кружок или одно фото")
    status = MOD_PENDING if config.moderation_enabled else MOD_APPROVED
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            """
            UPDATE users SET video_note_id = ?, dating_photo_id = ?,
                             is_active = CASE WHEN moderation = ? THEN 1 ELSE is_active END,
                             moderation = ?, moderated_at = NULL, reject_reason = NULL,
                             moderation_revision = moderation_revision + 1
            WHERE user_id = ? AND anketa_done = 1
            """,
            (video_note_id, dating_photo_id, MOD_REJECTED, status, user_id),
        )
        await conn.commit()
        return bool(cur.rowcount)


async def clear_profile_media(user_id: int) -> None:
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            """
            UPDATE users SET video_note_id = NULL, dating_photo_id = NULL,
                             anketa_done = 0, is_active = 0
            WHERE user_id = ?
            """,
            (user_id,),
        )
        await conn.commit()


async def record_circle_source(user_id: int, source: str, flow: str, stage: str, gender: str | None) -> None:
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute("INSERT INTO circle_source_events(user_id,source,flow,stage,gender,created_at) VALUES (?,?,?,?,?,?)",
                           (user_id, source, flow, stage, gender, int(time.time())))
        await conn.commit()


async def circle_source_stats() -> list[dict]:
    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT source,flow,stage,gender,COUNT(*) AS total,COUNT(DISTINCT user_id) AS people FROM circle_source_events GROUP BY source,flow,stage,gender ORDER BY flow,gender,source,stage")
        return [dict(r) for r in await cur.fetchall()]


async def set_active(user_id: int, active: bool) -> None:
    """Включает/выключает показ анкеты другим пользователям."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            "UPDATE users SET is_active = ? WHERE user_id = ?",
            (int(active), user_id),
        )
        await conn.commit()


async def has_profile(user_id: int) -> bool:
    """Есть ли у пользователя завершённая анкета с фото или кружком."""
    profile = await get_profile(user_id)
    return bool(
        profile
        and profile.get("anketa_done")
        and has_profile_media(profile)
        and profile.get("name")
    )


async def delete_profile(user_id: int) -> None:
    """Полностью удаляет анкету и историю её просмотров."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            """
            UPDATE users
               SET name = NULL, age = NULL, gender = NULL, looking_for = 'any',
                   city = NULL, bio = NULL, video_note_id = NULL, dating_photo_id = NULL,
                   anketa_done = 0, is_active = 0
             WHERE user_id = ?
            """,
            (user_id,),
        )
        await conn.execute("DELETE FROM dating_seen WHERE viewer_id = ?", (user_id,))
        await conn.commit()


async def touch(user_id: int) -> None:
    """Отмечает активность пользователя (для сортировки ленты)."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            "UPDATE users SET last_active = ? WHERE user_id = ?",
            (int(time.time()), user_id),
        )
        await conn.commit()


# ==========================================================================
# ЛЕНТА АНКЕТ
# ==========================================================================

async def next_candidate(viewer_id: int, excluded: tuple[int, ...] = ()) -> dict | None:
    """Следующая подходящая анкета для просмотра.

    Правила подбора:
      * анкета заполнена, есть фото или кружок, пользователь активен;
      * пол кандидата подходит под «кого ищу» у зрителя;
      * пол зрителя подходит под «кого ищет» кандидат;
      * анкету ещё не оценивали; входящие лайки и симпатии — отдельно;
      * порядок: закреплённые → активный буст (позже включён - выше) →
        все остальные случайно.

    Премиум сам по себе в ленте не поднимает: подписка даёт бесплатный буст
    раз в сутки, а поднимает именно буст.
    """
    exclude_sql = " AND u.user_id NOT IN (" + ",".join("?" for _ in excluded) + ")" if excluded else ""
    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT u.user_id, u.username, u.name, u.age, u.gender, u.looking_for,
                   u.city, u.bio, u.video_note_id, u.dating_photo_id, u.priority, u.premium_until,
                   u.boost_until
              FROM users u JOIN users v ON v.user_id = ?
             WHERE u.user_id != v.user_id
               AND u.banned = 0
               AND u.is_active = 1
               AND u.anketa_done = 1
               AND (u.video_note_id IS NOT NULL OR u.dating_photo_id IS NOT NULL)
               AND u.name IS NOT NULL
               AND COALESCE(u.moderation, 'approved') = 'approved'
               AND (COALESCE(v.looking_for, 'any') = 'any' OR u.gender = v.looking_for)
               AND (u.looking_for IS NULL OR u.looking_for = 'any' OR u.looking_for = COALESCE(v.gender, 'any'))
               AND u.user_id NOT IN (
                     SELECT target_id FROM dating_seen WHERE viewer_id = ?
                   )
               AND NOT EXISTS (SELECT 1 FROM dating_likes l
                                WHERE l.from_id = u.user_id AND l.to_id = v.user_id)
               AND NOT EXISTS (SELECT 1 FROM dating_likes l
                                WHERE l.from_id = v.user_id AND l.to_id = u.user_id)
               AND NOT EXISTS (SELECT 1 FROM dating_matches m
                                WHERE m.a_id = MIN(v.user_id, u.user_id)
                                  AND m.b_id = MAX(v.user_id, u.user_id))
             """ + exclude_sql + """
             -- ВАЖНО: strftime возвращает текст, а boost_until - число.
             -- Без CAST сравнение в SQLite всегда ложно, и приоритет
             -- молча перестаёт работать.
             ORDER BY u.priority DESC,
                      -- активный буст поднимает анкету в начало ленты
                      (COALESCE(u.boost_until, 0) > CAST(strftime('%s', 'now') AS INTEGER)) DESC,
                      -- среди забустивших: кто включил позже, тот выше
                      CASE WHEN COALESCE(u.boost_until, 0) > CAST(strftime('%s', 'now') AS INTEGER)
                           THEN COALESCE(u.boost_started_at, 0) ELSE 0 END DESC,
                      -- все остальные - в случайном порядке, без привилегий
                      RANDOM()
             LIMIT 1
            """,
            (
                viewer_id, viewer_id, *excluded,
            ),
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def mark_seen(viewer_id: int, target_id: int, action: str = "skip") -> None:
    """Запоминает, что зритель уже видел эту анкету."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            """
            INSERT INTO dating_seen (viewer_id, target_id, action, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(viewer_id, target_id)
            DO UPDATE SET action = excluded.action, created_at = excluded.created_at
            """,
            (viewer_id, target_id, action, int(time.time())),
        )
        await conn.commit()


async def reset_seen(viewer_id: int) -> int:
    """Очищает историю показов, кроме анкет, которым уже поставлен лайк.

    Нужно, когда анкеты в ленте закончились: пользователь сможет пройти круг
    заново, но повторно не увидит тех, кому уже писал симпатию.
    """
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            """
            DELETE FROM dating_seen
             WHERE viewer_id = ?
               AND target_id NOT IN (SELECT to_id FROM dating_likes WHERE from_id = ?)
            """,
            (viewer_id, viewer_id),
        )
        await conn.commit()
        return cur.rowcount or 0


async def candidates_left(viewer_id: int) -> int:
    """Число новых анкет, без входящих лайков и взаимных симпатий."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            """
            SELECT COUNT(*) FROM users u JOIN users v ON v.user_id = ?
             WHERE u.user_id != v.user_id
               AND u.banned = 0 AND u.is_active = 1 AND u.anketa_done = 1
               AND (u.video_note_id IS NOT NULL OR u.dating_photo_id IS NOT NULL) AND u.name IS NOT NULL
               AND COALESCE(u.moderation, 'approved') = 'approved'
               AND (COALESCE(v.looking_for, 'any') = 'any' OR u.gender = v.looking_for)
               AND (u.looking_for IS NULL OR u.looking_for = 'any' OR u.looking_for = COALESCE(v.gender, 'any'))
               AND u.user_id NOT IN (SELECT target_id FROM dating_seen WHERE viewer_id = ?)
               AND NOT EXISTS (SELECT 1 FROM dating_likes l
                                WHERE l.from_id = u.user_id AND l.to_id = v.user_id)
               AND NOT EXISTS (SELECT 1 FROM dating_likes l
                                WHERE l.from_id = v.user_id AND l.to_id = u.user_id)
               AND NOT EXISTS (SELECT 1 FROM dating_matches m
                                WHERE m.a_id = MIN(v.user_id, u.user_id)
                                  AND m.b_id = MAX(v.user_id, u.user_id))
            """,
            (viewer_id, viewer_id),
        )
        row = await cur.fetchone()
        return row[0] if row else 0


# ==========================================================================
# ЛАЙКИ И ВЗАИМНЫЕ СИМПАТИИ
# ==========================================================================

async def add_like(from_id: int, to_id: int, message: str | None = None) -> bool:
    """Ставит лайк. Возвращает True, если получилась взаимная симпатия."""
    now = int(time.time())
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            """
            INSERT INTO dating_likes (from_id, to_id, message, seen, created_at)
            VALUES (?, ?, ?, 0, ?)
            ON CONFLICT(from_id, to_id) DO UPDATE SET
                message = COALESCE(excluded.message, dating_likes.message),
                created_at = excluded.created_at
            """,
            (from_id, to_id, message, now),
        )

        cur = await conn.execute(
            "SELECT 1 FROM dating_likes WHERE from_id = ? AND to_id = ?",
            (to_id, from_id),
        )
        mutual = await cur.fetchone() is not None

        if mutual:
            a_id, b_id = sorted((from_id, to_id))
            await conn.execute(
                "INSERT OR IGNORE INTO dating_matches (a_id, b_id, created_at) "
                "VALUES (?, ?, ?)",
                (a_id, b_id, now),
            )
            # Взаимный лайк больше не «входящий» — прятать его в очереди незачем
            await conn.execute(
                "UPDATE dating_likes SET seen = 1 "
                "WHERE (from_id = ? AND to_id = ?) OR (from_id = ? AND to_id = ?)",
                (from_id, to_id, to_id, from_id),
            )

        await conn.commit()
        return mutual


# Лайк не считается ждущим ответа, если пользователь уже оценил эту анкету
# в ленте: решение принято, показывать её второй раз незачем. Без этого
# условия счётчик врал — писал «тебя лайкнули: 1», а показывать было нечего.
NOT_DECIDED = """
               AND l.from_id NOT IN (
                     SELECT target_id FROM dating_seen WHERE viewer_id = l.to_id
                   )
               AND NOT EXISTS (SELECT 1 FROM dating_likes out_l
                                WHERE out_l.from_id = l.to_id AND out_l.to_id = l.from_id)
               AND NOT EXISTS (SELECT 1 FROM dating_matches m
                                WHERE m.a_id = MIN(l.from_id, l.to_id)
                                  AND m.b_id = MAX(l.from_id, l.to_id))
"""


async def get_pending_like(user_id: int, excluded: tuple[int, ...] = ()) -> dict | None:
    """Самый старый непросмотренный входящий лайк вместе с анкетой автора."""
    exclude_sql = " AND u.user_id NOT IN (" + ",".join("?" for _ in excluded) + ")" if excluded else ""
    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT u.user_id, u.username, u.name, u.age, u.gender, u.city,
                   u.bio, u.video_note_id, u.dating_photo_id, u.premium_until, l.message, l.created_at
              FROM dating_likes l
              JOIN users u ON u.user_id = l.from_id
             WHERE l.to_id = ?
               AND l.seen = 0
               AND u.banned = 0 AND u.is_active = 1
               AND u.anketa_done = 1 AND u.name IS NOT NULL
               AND (u.video_note_id IS NOT NULL OR u.dating_photo_id IS NOT NULL)
               AND COALESCE(u.moderation, 'approved') = 'approved'
             """ + NOT_DECIDED + exclude_sql + """
             ORDER BY l.created_at ASC
             LIMIT 1
            """,
            (user_id, *excluded),
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def mark_like_seen(from_id: int, to_id: int) -> None:
    """Помечает входящий лайк как обработанный."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            "UPDATE dating_likes SET seen = 1 WHERE from_id = ? AND to_id = ?",
            (from_id, to_id),
        )
        await conn.commit()


async def pending_likes_count(user_id: int) -> int:
    """Сколько входящих лайков ждёт ответа."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            """
            SELECT COUNT(*)
              FROM dating_likes l
              JOIN users u ON u.user_id = l.from_id
             WHERE l.to_id = ? AND l.seen = 0 AND u.banned = 0 AND u.is_active = 1
               AND u.anketa_done = 1 AND (u.video_note_id IS NOT NULL OR u.dating_photo_id IS NOT NULL) AND u.name IS NOT NULL
               AND COALESCE(u.moderation, 'approved') = 'approved'
             """ + NOT_DECIDED + """
            """,
            (user_id,),
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def users_to_notify_about_likes(cooldown_hours: int) -> list[dict]:
    """Кому пора напомнить о непросмотренных лайках.

    Берём только тех, у кого есть заполненная анкета и кого не тревожили
    дольше cooldown_hours — иначе напоминание превращается в спам.
    """
    now = int(time.time())
    threshold = now - cooldown_hours * 3600

    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT u.user_id, COUNT(*) AS pending
              FROM dating_likes l
              JOIN users u ON u.user_id = l.to_id
              JOIN users a ON a.user_id = l.from_id
             WHERE l.seen = 0
               AND u.banned = 0
               AND u.anketa_done = 1
               AND (u.video_note_id IS NOT NULL OR u.dating_photo_id IS NOT NULL)
               AND COALESCE(u.likes_notified_at, 0) < ?
               AND a.banned = 0 AND a.is_active = 1
               AND a.anketa_done = 1 AND a.name IS NOT NULL
               AND (a.video_note_id IS NOT NULL OR a.dating_photo_id IS NOT NULL)
               AND COALESCE(a.moderation, 'approved') = 'approved'
             """ + NOT_DECIDED + """
             GROUP BY l.to_id
            """,
            (threshold,),
        )
        return [dict(row) for row in await cur.fetchall()]


async def users_for_teaser(cooldown_hours: int, inactive_hours: int) -> list[dict]:
    """Кому отправить зазывающее сообщение.

    Берём только с заполненной анкетой, кого не звали дольше cooldown_hours
    и кто не заходил inactive_hours: писать активному человеку «вернись»
    бессмысленно, он и так в боте.

    Дополнительно проверяем, что звать есть куда: либо ждут непросмотренные
    симпатии, либо в ленте осталась хотя бы одна анкета. Иначе человек жмёт
    «Глянуть» и упирается в «Анкеты закончились».

    В поле matches — число непросмотренных симпатий: по нему выбираем, куда
    вести, в ленту или в «Мои симпатии».
    """
    now = int(time.time())
    cooldown = now - cooldown_hours * 3600
    inactive = now - inactive_hours * 3600

    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT u.user_id,
                   (SELECT COUNT(*) FROM dating_matches m
                     WHERE (m.a_id = u.user_id AND m.seen_a = 0)
                        OR (m.b_id = u.user_id AND m.seen_b = 0)) AS matches
              FROM users u
             WHERE u.banned = 0
               AND u.anketa_done = 1
               AND (u.video_note_id IS NOT NULL OR u.dating_photo_id IS NOT NULL)
               AND COALESCE(u.teaser_notified_at, 0) < ?
               AND COALESCE(u.last_active, 0) < ?
               AND (
                     -- есть непросмотренные симпатии
                     EXISTS (
                       SELECT 1 FROM dating_matches m
                        WHERE (m.a_id = u.user_id AND m.seen_a = 0)
                           OR (m.b_id = u.user_id AND m.seen_b = 0)
                     )
                     -- или в ленте осталась хотя бы одна анкета
                     OR EXISTS (
                       SELECT 1 FROM users c
                        WHERE c.user_id != u.user_id
                          AND c.banned = 0
                          AND c.is_active = 1
                          AND c.anketa_done = 1
                          AND (c.video_note_id IS NOT NULL OR c.dating_photo_id IS NOT NULL)
                          AND COALESCE(c.moderation, 'approved') = 'approved'
                          AND (COALESCE(u.looking_for, 'any') = 'any'
                               OR c.gender = u.looking_for)
                          AND (COALESCE(c.looking_for, 'any') = 'any'
                               OR c.looking_for = u.gender)
                          AND c.user_id NOT IN (
                                SELECT target_id FROM dating_seen
                                 WHERE viewer_id = u.user_id
                              )
                          AND c.name IS NOT NULL
                          AND NOT EXISTS (SELECT 1 FROM dating_likes l
                                          WHERE l.from_id = c.user_id AND l.to_id = u.user_id)
                          AND NOT EXISTS (SELECT 1 FROM dating_likes l
                                          WHERE l.from_id = u.user_id AND l.to_id = c.user_id)
                          AND NOT EXISTS (SELECT 1 FROM dating_matches m
                                          WHERE m.a_id = MIN(c.user_id, u.user_id)
                                            AND m.b_id = MAX(c.user_id, u.user_id))
                     )
                   )
             LIMIT 500
            """,
            (cooldown, inactive),
        )
        return [dict(row) for row in await cur.fetchall()]


async def mark_teaser_notified(user_id: int) -> None:
    """Запоминает момент отправки зазывающего сообщения."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            "UPDATE users SET teaser_notified_at = ? WHERE user_id = ?",
            (int(time.time()), user_id),
        )
        await conn.commit()


async def mark_likes_notified(user_id: int) -> None:
    """Запоминает момент напоминания, чтобы не слать его повторно."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            "UPDATE users SET likes_notified_at = ? WHERE user_id = ?",
            (int(time.time()), user_id),
        )
        await conn.commit()


async def likes_received_count(user_id: int) -> int:
    """Всего лайков получено."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM dating_likes WHERE to_id = ?", (user_id,)
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def dislikes_received_count(user_id: int) -> int:
    """Сколько раз анкету пролистали дальше (дизлайк)."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM dating_seen WHERE target_id = ? AND action = 'dislike'",
            (user_id,),
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def matches_count(user_id: int) -> int:
    """Сколько взаимных симпатий у пользователя."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM dating_matches WHERE a_id = ? OR b_id = ?",
            (user_id, user_id),
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def get_matches(
    user_id: int, limit: int = 20, only_unseen: bool = True
) -> list[dict]:
    """Взаимные симпатии с анкетами.

    only_unseen=True — только те, которые пользователь ещё не открывал:
    раздел работает как входящие, просмотренные из него уходят.
    Отметка своя у каждой стороны: seen_a для a_id, seen_b для b_id.
    """
    unseen = (
        " AND ((m.a_id = ? AND m.seen_a = 0) OR (m.b_id = ? AND m.seen_b = 0))"
        if only_unseen
        else ""
    )
    args = [user_id, user_id, user_id]
    if only_unseen:
        args += [user_id, user_id]
    args.append(limit)

    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            f"""
            SELECT u.user_id, u.username, u.name, u.age, u.gender, u.bio,
                   u.city, u.bio, u.video_note_id, u.dating_photo_id, u.premium_until, m.created_at
              FROM dating_matches m
              JOIN users u
                ON u.user_id = CASE WHEN m.a_id = ? THEN m.b_id ELSE m.a_id END
             -- Забаненные и удалившие анкету пропадают и отсюда: держать
             -- контакт того, кого выгнали, незачем
             WHERE (m.a_id = ? OR m.b_id = ?)
               AND u.banned = 0
               AND (u.video_note_id IS NOT NULL OR u.dating_photo_id IS NOT NULL){unseen}
             ORDER BY m.created_at DESC
             LIMIT ?
            """,
            tuple(args),
        )
        return [dict(row) for row in await cur.fetchall()]


async def mark_match_seen(user_id: int, other_id: int) -> None:
    """Отмечает симпатию просмотренной — для одной стороны."""
    a_id, b_id = sorted((user_id, other_id))
    column = "seen_a" if user_id == a_id else "seen_b"

    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            f"UPDATE dating_matches SET {column} = 1 WHERE a_id = ? AND b_id = ?",
            (a_id, b_id),
        )
        await conn.commit()


async def unseen_matches_count(user_id: int) -> int:
    """Сколько симпатий ещё не открыто."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM dating_matches "
            " WHERE (a_id = ? AND seen_a = 0) OR (b_id = ? AND seen_b = 0)",
            (user_id, user_id),
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def profile_views_count(user_id: int) -> int:
    """Сколько раз анкету показали другим."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM dating_seen WHERE target_id = ?", (user_id,)
        )
        row = await cur.fetchone()
        return row[0] if row else 0


# ==========================================================================
# МОДЕРАЦИЯ АНКЕТ
# ==========================================================================

async def moderation_queue(limit: int = 50) -> list[dict]:
    """Анкеты, ждущие проверки, — самые старые первыми."""
    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT user_id, username, name, age, gender, looking_for, bio,
                   video_note_id, dating_photo_id, last_active, moderation_revision
              FROM users
             WHERE anketa_done = 1
               AND (video_note_id IS NOT NULL OR dating_photo_id IS NOT NULL)
               AND COALESCE(moderation, 'approved') = ?
               AND banned = 0
             ORDER BY COALESCE(last_active, 0) ASC
             LIMIT ?
            """,
            (MOD_PENDING, limit),
        )
        return [dict(row) for row in await cur.fetchall()]


async def moderation_count() -> int:
    """Сколько анкет в очереди на модерацию."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM users WHERE anketa_done = 1 "
            "AND (video_note_id IS NOT NULL OR dating_photo_id IS NOT NULL) AND banned = 0 "
            "AND COALESCE(moderation, 'approved') = ?",
            (MOD_PENDING,),
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def set_moderation(
    user_id: int, status: str, reason: str | None = None, *,
    revision: int | None = None, ban: bool = False,
) -> bool:
    """Меняет статус модерации. False — если статус уже был выставлен.

    Проверка на текущий статус защищает от двойного нажатия: два админа не
    смогут одобрить и отклонить одну и ту же анкету наперегонки.
    """
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            """
            UPDATE users
               SET moderation = ?, moderated_at = ?, reject_reason = ?,
                   is_active = CASE WHEN ? THEN 0 ELSE is_active END,
                   banned = CASE WHEN ? THEN 1 ELSE banned END
             WHERE user_id = ? AND COALESCE(moderation, 'approved') = ?
               AND anketa_done = 1
               AND (? IS NULL OR moderation_revision = ?)
            """,
            (status, int(time.time()), reason, status == MOD_REJECTED, ban,
             user_id, MOD_PENDING, revision, revision),
        )
        await conn.commit()
        return bool(cur.rowcount)


async def get_moderation(user_id: int) -> str:
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COALESCE(moderation, 'approved') FROM users WHERE user_id = ?",
            (user_id,),
        )
        row = await cur.fetchone()
        return row[0] if row else MOD_APPROVED


# ==========================================================================
# ОТМЕНА РЕШЕНИЯ («предыдущая анкета»)
# ==========================================================================

async def undo_decision(viewer_id: int, target_id: int, mode: str = "feed") -> bool:
    """Отменяет оценку только внутри прежнего раздела; симпатии не трогает."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute("BEGIN IMMEDIATE")
        a_id, b_id = sorted((viewer_id, target_id))
        cur = await conn.execute(
            "SELECT 1 FROM dating_matches WHERE a_id = ? AND b_id = ?", (a_id, b_id)
        )
        if await cur.fetchone() is not None:
            return False
        cur = await conn.execute(
            "SELECT 1 FROM dating_likes WHERE from_id = ? AND to_id = ?", (target_id, viewer_id)
        )
        incoming = await cur.fetchone() is not None
        if incoming != (mode == "incoming"):
            return False
        await conn.execute(
            "DELETE FROM dating_seen WHERE viewer_id = ? AND target_id = ?",
            (viewer_id, target_id),
        )
        await conn.execute(
            "DELETE FROM dating_likes WHERE from_id = ? AND to_id = ?",
            (viewer_id, target_id),
        )
        if incoming:
            await conn.execute(
                "UPDATE dating_likes SET seen = 0 WHERE from_id = ? AND to_id = ?",
                (target_id, viewer_id),
            )
        await conn.commit()
        return True


async def record_message(from_id: int, to_id: int, message: str) -> None:
    """Запоминает, что сообщение этому человеку уже отправлено.

    Хранится отдельно от лайка: undo_decision стирает лайк, но не эту запись,
    поэтому повторно написать нельзя даже после возврата к анкете.
    """
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            "INSERT OR IGNORE INTO dating_messages (from_id, to_id, message, created_at) "
            "VALUES (?, ?, ?, ?)",
            (from_id, to_id, message, int(time.time())),
        )
        await conn.commit()


async def get_sent_message(from_id: int, to_id: int) -> str | None:
    """Текст ранее отправленного сообщения (или None)."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT message FROM dating_messages WHERE from_id = ? AND to_id = ?",
            (from_id, to_id),
        )
        row = await cur.fetchone()
        return row[0] if row else None


async def was_seen(viewer_id: int, target_id: int) -> str | None:
    """Как зритель уже оценил анкету: like / dislike / report, либо None."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT action FROM dating_seen WHERE viewer_id = ? AND target_id = ?",
            (viewer_id, target_id),
        )
        row = await cur.fetchone()
        return row[0] if row else None


async def random_onboarding_circles(exclude_id: int, gender: str, limit: int = 3) -> list[dict]:
    """Случайные активные анкеты с кружками нужного пола для знакомства новичка."""
    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT user_id, username, name, age, gender, bio, video_note_id,
                   premium_until
              FROM users
             WHERE user_id != ?
               AND gender = ?
               AND banned = 0
               AND is_active = 1
               AND anketa_done = 1
               AND video_note_id IS NOT NULL
               AND name IS NOT NULL
               AND COALESCE(moderation, 'approved') = 'approved'
             ORDER BY RANDOM()
             LIMIT ?
            """,
            (exclude_id, gender, limit),
        )
        return [dict(row) for row in await cur.fetchall()]


async def random_profiles(exclude_id: int, limit: int = 2) -> list[dict]:
    """Случайные живые анкеты — для знакомства новичка с ботом.

    Показываем настоящие кружки, а не текст: так сразу понятно, что тут
    вообще происходит и ради чего заполнять анкету.
    """
    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT user_id, username, name, age, gender, bio, video_note_id, dating_photo_id,
                   premium_until
              FROM users
             WHERE user_id != ?
               AND banned = 0
               AND is_active = 1
               AND anketa_done = 1
               AND (video_note_id IS NOT NULL OR dating_photo_id IS NOT NULL)
               AND name IS NOT NULL
               AND COALESCE(moderation, 'approved') = 'approved'
             ORDER BY RANDOM()
             LIMIT ?
            """,
            (exclude_id, limit),
        )
        return [dict(row) for row in await cur.fetchall()]


async def any_circle() -> str | None:
    """Любой рабочий кружок из базы — для тестового показа анкеты."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT video_note_id FROM users "
            " WHERE video_note_id IS NOT NULL AND anketa_done = 1 AND banned = 0 "
            " ORDER BY COALESCE(last_active, 0) DESC LIMIT 1"
        )
        row = await cur.fetchone()
        return row[0] if row else None


async def likes_given_count(user_id: int) -> int:
    """Сколько лайков пользователь поставил (для подсказки новичку)."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM dating_likes WHERE from_id = ?", (user_id,)
        )
        row = await cur.fetchone()
        return row[0] if row else 0


# ==========================================================================
# ТОП НЕДЕЛИ
# ==========================================================================
#
# Место в топе — по числу лайков, полученных за текущую неделю. Неделя
# («сезон») считается номером: int(time.time()) // 604800. Отдельной таблицы
# сезонов нет намеренно — номер вычисляется и не может рассинхронизироваться.

WEEK = 7 * 86400


def current_season() -> int:
    """Номер текущей недели."""
    return int(time.time()) // WEEK


def season_starts_at(season: int | None = None) -> int:
    return (season if season is not None else current_season()) * WEEK


def season_ends_at(season: int | None = None) -> int:
    return ((season if season is not None else current_season()) + 1) * WEEK


async def top_by_likes(limit: int = 3, season: int | None = None) -> list[dict]:
    """Топ анкет по лайкам за неделю.

    Считаем только лайки этой недели: иначе таблица застынет — те, кто
    пришёл первым, накопят лайков навсегда, и новичкам не подняться.

    При равенстве лайков выше тот, кто набрал их раньше: место всегда
    определено однозначно, ничьих в таблице не бывает.
    """
    start = season_starts_at(season)
    end = season_ends_at(season)

    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT u.user_id, u.username, u.name, u.age, u.gender, u.bio,
                   u.video_note_id, u.dating_photo_id, u.premium_until,
                   COUNT(*) AS likes,
                   MAX(l.created_at) AS last_like
              FROM dating_likes l
              JOIN users u ON u.user_id = l.to_id
             WHERE l.created_at >= ? AND l.created_at < ?
               AND u.banned = 0
               AND u.anketa_done = 1
               AND (u.video_note_id IS NOT NULL OR u.dating_photo_id IS NOT NULL)
               AND COALESCE(u.moderation, 'approved') = 'approved'
             GROUP BY l.to_id
             ORDER BY likes DESC, last_like ASC
             LIMIT ?
            """,
            (start, end, limit),
        )
        return [dict(row) for row in await cur.fetchall()]


async def top_place(user_id: int, season: int | None = None) -> tuple[int, int]:
    """(место в топе, лайков за неделю). Место 0 — лайков пока нет.

    Считаем по всей таблице, а не только по первой десятке: человеку важно
    видеть своё место, даже если он двадцатый.
    """
    start = season_starts_at(season)
    end = season_ends_at(season)

    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(*), MAX(created_at) FROM dating_likes "
            " WHERE to_id = ? AND created_at >= ? AND created_at < ?",
            (user_id, start, end),
        )
        row = await cur.fetchone()
        likes, last_like = (row[0] or 0), (row[1] or 0)

        if not likes:
            return 0, 0

        cur = await conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT l.to_id, COUNT(*) AS c, MAX(l.created_at) AS last_like
                  FROM dating_likes l
                  JOIN users u ON u.user_id = l.to_id
                 WHERE l.created_at >= ? AND l.created_at < ?
                   AND u.banned = 0 AND u.anketa_done = 1
                   AND (u.video_note_id IS NOT NULL OR u.dating_photo_id IS NOT NULL)
                 GROUP BY l.to_id
                HAVING c > ? OR (c = ? AND last_like < ?)
            )
            """,
            (start, end, likes, likes, last_like),
        )
        row = await cur.fetchone()
        return (row[0] if row else 0) + 1, likes


async def top_participants(season: int | None = None) -> int:
    """Сколько анкет вообще получили лайки за неделю."""
    start = season_starts_at(season)
    end = season_ends_at(season)

    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(DISTINCT to_id) FROM dating_likes "
            " WHERE created_at >= ? AND created_at < ?",
            (start, end),
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def pin_onboarding_profile(slot: int, source_user_id: int) -> bool:
    """Закрепляет анкету пользователя в витрину для новичков.

    Копирует имя, возраст, пол, описание и кружок в отдельную таблицу —
    после этого запись не зависит от users: анкету можно удалить, скрыть
    или забанить пользователя, а витрина не изменится.

    slot — порядковый номер показа (0 = первая, 1 = вторая и так далее).
    Повторный вызов с тем же slot заменяет прежнюю закреплённую анкету.
    False — у пользователя нет анкеты с фото или кружком.
    """
    profile = await get_profile(source_user_id)
    if not has_profile_media(profile):
        return False

    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            """
            INSERT OR REPLACE INTO onboarding_pins
                (slot, source_user_id, name, age, gender, bio,
                 video_note_id, dating_photo_id, pinned_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                slot, source_user_id,
                profile.get("name"), profile.get("age"), profile.get("gender"),
                profile.get("bio"), profile.get("video_note_id"), profile.get("dating_photo_id"), int(time.time()),
            ),
        )
        await conn.commit()
        return True


async def unpin_onboarding_profile(slot: int) -> bool:
    """Снимает закрепление с одного слота."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "DELETE FROM onboarding_pins WHERE slot = ?", (slot,)
        )
        await conn.commit()
        return bool(cur.rowcount)


async def get_onboarding_pins() -> list[dict]:
    """Все закреплённые демо-анкеты по порядку слотов."""
    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            "SELECT * FROM onboarding_pins ORDER BY slot ASC"
        )
        return [dict(row) for row in await cur.fetchall()]


async def top_award(season: int, place: int, user_id: int, days: int) -> bool:
    """Фиксирует приз за место. False — за это место уже награждали."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "INSERT OR IGNORE INTO top_awards "
            " (season, place, user_id, days, created_at) VALUES (?, ?, ?, ?, ?)",
            (season, place, user_id, days, int(time.time())),
        )
        await conn.commit()
        return bool(cur.rowcount)


async def top_season_awarded(season: int) -> bool:
    """Уже подводили итоги этой недели?"""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM top_awards WHERE season = ?", (season,)
        )
        row = await cur.fetchone()
        return bool(row and row[0])


# ==========================================================================
# ЖАЛОБЫ
# ==========================================================================

async def add_complaint(from_id: int, to_id: int, reason: str) -> None:
    """Сохраняет жалобу на анкету."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            "INSERT INTO dating_complaints (from_id, to_id, reason, created_at) "
            "VALUES (?, ?, ?, ?)",
            (from_id, to_id, reason, int(time.time())),
        )
        await conn.commit()


async def complaints_queue(limit: int = 50) -> list[dict]:
    """Анкеты, на которые пожаловались, — сгруппированы по пользователю.

    Возвращает и саму анкету (имя, возраст, кружок), и сводку по жалобам:
    сколько их и с какими причинами. Разбирать удобнее по анкете, а не по
    каждой жалобе отдельно — на одного человека их обычно несколько.
    """
    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT c.to_id                    AS user_id,
                   COUNT(*)                   AS complaints,
                   MAX(c.created_at)          AS last_at,
                   GROUP_CONCAT(DISTINCT c.reason) AS reasons,
                   u.username, u.name, u.age, u.gender, u.bio,
                   u.video_note_id, u.dating_photo_id, u.banned, u.is_active
              FROM dating_complaints c
              LEFT JOIN users u ON u.user_id = c.to_id
             GROUP BY c.to_id
             ORDER BY complaints DESC, last_at DESC
             LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in await cur.fetchall()]


async def complaints_targets_count() -> int:
    """Сколько анкет с жалобами ждут разбора."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(DISTINCT to_id) FROM dating_complaints"
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def complaint_authors(user_id: int, limit: int = 10) -> list[dict]:
    """Кто именно жаловался на анкету."""
    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT c.from_id, c.reason, c.created_at, u.username
              FROM dating_complaints c
              LEFT JOIN users u ON u.user_id = c.from_id
             WHERE c.to_id = ?
             ORDER BY c.created_at DESC
             LIMIT ?
            """,
            (user_id, limit),
        )
        return [dict(row) for row in await cur.fetchall()]


async def clear_complaints(user_id: int) -> int:
    """Снимает все жалобы с анкеты (жалобы признаны необоснованными)."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "DELETE FROM dating_complaints WHERE to_id = ?", (user_id,)
        )
        await conn.commit()
        return cur.rowcount or 0


async def complaints_count(user_id: int) -> int:
    """Сколько жалоб получила анкета."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM dating_complaints WHERE to_id = ?", (user_id,)
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def set_ban_reason(user_id: int, reason: str | None) -> None:
    """Сохраняет причину блокировки."""
    async with aiosqlite.connect(config.db_path) as conn:
        await conn.execute(
            "UPDATE users SET ban_reason = ? WHERE user_id = ?", (reason, user_id)
        )
        await conn.commit()


async def get_ban_reason(user_id: int) -> str | None:
    async with aiosqlite.connect(config.db_path) as conn:
        try:
            cur = await conn.execute(
                "SELECT ban_reason FROM users WHERE user_id = ?", (user_id,)
            )
        except Exception:
            return None
        row = await cur.fetchone()
        return row[0] if row else None


async def banned_users(limit: int = 50, offset: int = 0) -> list[dict]:
    """Список заблокированных: кто, когда и за что."""
    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT user_id, username, name, ban_reason, last_active
              FROM users
             WHERE banned = 1
             ORDER BY COALESCE(last_active, 0) DESC
             LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )
        return [dict(row) for row in await cur.fetchall()]


async def banned_count() -> int:
    """Сколько всего заблокированных."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute("SELECT COUNT(*) FROM users WHERE banned = 1")
        row = await cur.fetchone()
        return row[0] if row else 0


async def profiles_viewed_count(user_id: int) -> int:
    """Сколько анкет пользователь просмотрел за всё время."""
    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM dating_seen WHERE viewer_id = ?", (user_id,)
        )
        row = await cur.fetchone()
        return row[0] if row else 0


PHOTO_PROFILE_FILTER = "anketa_done = 1 AND NULLIF(dating_photo_id, '') IS NOT NULL"


async def admin_photo_profiles_page(page: int, page_size: int) -> tuple[int, int, list[dict]]:
    """Возвращает число фотоанкет и запрошенную страницу из одного снимка базы."""
    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        await conn.execute("BEGIN")
        cur = await conn.execute(f"SELECT COUNT(*) FROM users WHERE {PHOTO_PROFILE_FILTER}")
        total = (await cur.fetchone())[0]
        page = max(0, min(page, (total - 1) // page_size))
        cur = await conn.execute(
            f"""
            SELECT user_id, username, name, age, is_active, banned,
                   COALESCE(moderation, 'approved') AS moderation
            FROM users
            WHERE {PHOTO_PROFILE_FILTER}
            ORDER BY last_active DESC, user_id DESC
            LIMIT ? OFFSET ?
            """,
            (page_size, page * page_size),
        )
        return total, page, [dict(row) for row in await cur.fetchall()]


async def admin_stats() -> dict:
    """Сводка по знакомствам для админской статистики."""
    now = int(time.time())
    day, week, month = now - 86400, now - 7 * 86400, now - 30 * 86400

    async with aiosqlite.connect(config.db_path) as conn:
        conn.row_factory = aiosqlite.Row

        async def num(sql: str, args: tuple = ()) -> int:
            try:
                cur = await conn.execute(sql, args)
                row = await cur.fetchone()
                return (row[0] or 0) if row else 0
            except Exception:
                return 0

        anketa = "anketa_done = 1 AND (video_note_id IS NOT NULL OR dating_photo_id IS NOT NULL) AND banned = 0"

        stats = {
            "profiles": await num(f"SELECT COUNT(*) FROM users WHERE {anketa}"),
            "photo_profiles": await num(f"SELECT COUNT(*) FROM users WHERE {PHOTO_PROFILE_FILTER}"),
            "profiles_active": await num(
                f"SELECT COUNT(*) FROM users WHERE {anketa} AND is_active = 1"
            ),
            "profiles_male": await num(
                f"SELECT COUNT(*) FROM users WHERE {anketa} AND gender = 'male'"
            ),
            "profiles_female": await num(
                f"SELECT COUNT(*) FROM users WHERE {anketa} AND gender = 'female'"
            ),
            "profiles_day": await num(
                f"SELECT COUNT(*) FROM users WHERE {anketa} AND last_active >= ?", (day,)
            ),
            "moderation": await num(
                "SELECT COUNT(*) FROM users WHERE anketa_done = 1 "
                "AND COALESCE(moderation, 'approved') = 'pending'"
            ),

            "views": await num("SELECT COUNT(*) FROM dating_seen"),
            "views_day": await num(
                "SELECT COUNT(*) FROM dating_seen WHERE created_at >= ?", (day,)
            ),
            "views_week": await num(
                "SELECT COUNT(*) FROM dating_seen WHERE created_at >= ?", (week,)
            ),

            "dau": await num(
                "SELECT COUNT(DISTINCT viewer_id) FROM dating_seen WHERE created_at >= ?",
                (day,),
            ),
            "wau": await num(
                "SELECT COUNT(DISTINCT viewer_id) FROM dating_seen WHERE created_at >= ?",
                (week,),
            ),
            "mau": await num(
                "SELECT COUNT(DISTINCT viewer_id) FROM dating_seen WHERE created_at >= ?",
                (month,),
            ),

            "likes": await num("SELECT COUNT(*) FROM dating_likes"),
            "likes_day": await num(
                "SELECT COUNT(*) FROM dating_likes WHERE created_at >= ?", (day,)
            ),
            "skips": await num(
                "SELECT COUNT(*) FROM dating_seen WHERE action = 'dislike'"
            ),
            "matches": await num("SELECT COUNT(*) FROM dating_matches"),
            "matches_day": await num(
                "SELECT COUNT(*) FROM dating_matches WHERE created_at >= ?", (day,)
            ),
            "messages": await num("SELECT COUNT(*) FROM dating_messages"),
            "pending_likes": await num(
                "SELECT COUNT(*) FROM dating_likes WHERE seen = 0"
            ),
            "complaints": await num("SELECT COUNT(*) FROM dating_complaints"),
            "premium": await num(
                "SELECT COUNT(*) FROM users WHERE COALESCE(premium_until, 0) > ?", (now,)
            ),
        }

        # Доля лайков среди всех оценок
        decided = stats["likes"] + stats["skips"]
        stats["like_rate"] = round(stats["likes"] / decided * 100, 1) if decided else 0.0
        stats["avg_views"] = (
            round(stats["views"] / stats["dau"], 2) if stats["dau"] else 0.0
        )

        # Топ анкет по полученным лайкам
        try:
            cur = await conn.execute(
                """
                SELECT u.user_id, u.username, u.name, COUNT(*) AS likes
                  FROM dating_likes l
                  JOIN users u ON u.user_id = l.to_id
                 GROUP BY l.to_id
                 ORDER BY likes DESC
                 LIMIT 5
                """
            )
            stats["top_liked"] = [dict(r) for r in await cur.fetchall()]
        except Exception:
            stats["top_liked"] = []

    return stats


async def dating_stats() -> dict:
    """Сводная статистика по режиму знакомств (для админки)."""
    async with aiosqlite.connect(config.db_path) as conn:
        async def scalar(sql: str, args: tuple = ()) -> int:
            cur = await conn.execute(sql, args)
            row = await cur.fetchone()
            return row[0] if row else 0

        return {
            "profiles": await scalar(
                "SELECT COUNT(*) FROM users WHERE anketa_done = 1 "
                "AND (video_note_id IS NOT NULL OR dating_photo_id IS NOT NULL)"
            ),
            "active": await scalar(
                "SELECT COUNT(*) FROM users WHERE anketa_done = 1 AND is_active = 1 "
                "AND (video_note_id IS NOT NULL OR dating_photo_id IS NOT NULL)"
            ),
            "likes": await scalar("SELECT COUNT(*) FROM dating_likes"),
            "matches": await scalar("SELECT COUNT(*) FROM dating_matches"),
            "complaints": await scalar("SELECT COUNT(*) FROM dating_complaints"),
        }
