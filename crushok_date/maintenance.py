"""
maintenance.py — диагностика и очистка базы.

Зачем нужен
-----------
Telegram привязывает file_id к конкретному боту. Если база переехала с другого
токена (или кружки удалили на стороне Telegram), все сохранённые file_id
становятся мёртвыми: бот пытается их отправить, получает ошибку и показывает
пользователю «Этот кружок повреждён». Такие записи надо вычищать.

Плюс со временем копится структурный мусор: просмотры и реакции на удалённые
кружки, лайки на удалённых пользователей, тестовые seed-профили от /seed.

Используется из двух мест:
  * команда /cleanup у админа прямо в боте;
  * скрипт cleanup_db.py из консоли.
"""

import logging
import shutil
import time
from typing import Awaitable, Callable

import aiosqlite

from config import config

logger = logging.getLogger(__name__)

# Префикс file_id для video note. Другие типы (обычное видео, документ, фото)
# в ленте кружков делать нечего — они всё равно не отправятся как кружок.
VIDEO_NOTE_PREFIX = "DQAC"

# Пауза между запросами к Telegram, чтобы не поймать флуд-лимит
CHECK_DELAY = 0.05

AliveChecker = Callable[[str], Awaitable[bool]]


# ==========================================================================
# ДИАГНОСТИКА
# ==========================================================================

async def collect_report() -> dict:
    """Считает, что и сколько лежит в базе. Ничего не меняет."""
    async with aiosqlite.connect(config.db_path) as conn:
        async def n(sql: str) -> int:
            cur = await conn.execute(sql)
            row = await cur.fetchone()
            return row[0] if row else 0

        async def safe(sql: str) -> int:
            try:
                return await n(sql)
            except Exception:
                return 0

        return {
            "users": await n("SELECT COUNT(*) FROM users"),
            "seed_users": await n("SELECT COUNT(*) FROM users WHERE is_seed = 1"),
            "kruzhki": await n("SELECT COUNT(*) FROM kruzhki"),
            "bad_prefix": await n(
                "SELECT COUNT(*) FROM kruzhki "
                f"WHERE video_id IS NULL OR video_id NOT LIKE '{VIDEO_NOTE_PREFIX}%'"
            ),
            "profiles": await safe(
                "SELECT COUNT(*) FROM users WHERE video_note_id IS NOT NULL"
            ),
            "profiles_bad_prefix": await safe(
                "SELECT COUNT(*) FROM users WHERE video_note_id IS NOT NULL "
                f"AND video_note_id NOT LIKE '{VIDEO_NOTE_PREFIX}%'"
            ),
            "orphan_views": await n(
                "SELECT COUNT(*) FROM kruzhok_views "
                "WHERE kruzhok_id NOT IN (SELECT kruzhok_id FROM kruzhki)"
            ),
            "orphan_reactions": await n(
                "SELECT COUNT(*) FROM reactions "
                "WHERE kruzhok_id NOT IN (SELECT kruzhok_id FROM kruzhki)"
            ),
            "orphan_anketa_views": await n(
                "SELECT COUNT(*) FROM anketa_views "
                "WHERE target_id NOT IN (SELECT user_id FROM users)"
            ),
            "orphan_likes": await safe(
                "SELECT COUNT(*) FROM dating_likes "
                "WHERE from_id NOT IN (SELECT user_id FROM users) "
                "   OR to_id NOT IN (SELECT user_id FROM users)"
            ),
            "orphan_seen": await safe(
                "SELECT COUNT(*) FROM dating_seen "
                "WHERE target_id NOT IN (SELECT user_id FROM users)"
            ),
        }


def format_report(report: dict) -> str:
    """Человекочитаемая сводка (используется и в боте, и в консоли)."""
    return (
        f"👥 Пользователей: {report['users']} "
        f"(тестовых seed: {report['seed_users']})\n"
        f"🎥 Кружков в ленте: {report['kruzhki']} "
        f"(с неверным форматом: {report['bad_prefix']})\n"
        f"🪪 Анкет с кружком: {report['profiles']} "
        f"(с неверным форматом: {report['profiles_bad_prefix']})\n\n"
        f"🗑 Просмотров на удалённые кружки: {report['orphan_views']}\n"
        f"🗑 Реакций на удалённые кружки: {report['orphan_reactions']}\n"
        f"🗑 Просмотров анкет без пользователя: {report['orphan_anketa_views']}\n"
        f"🗑 Лайков без пользователя: {report['orphan_likes']}\n"
        f"🗑 Записей показов без пользователя: {report['orphan_seen']}"
    )


# ==========================================================================
# ПРОВЕРКА FILE_ID
# ==========================================================================

async def find_dead_file_ids(is_alive: AliveChecker) -> tuple[list[int], list[int]]:
    """Ищет мёртвые file_id.

    Возвращает (id кружков в ленте, user_id анкет с нерабочим кружком).
    Проверка идёт через переданную функцию is_alive — обычно это обёртка над
    bot.get_file(): если Telegram не знает file_id, он отдаёт ошибку.

    Одинаковые file_id проверяются один раз — в базе бывают дубли.
    """
    import asyncio

    dead_kruzhki: list[int] = []
    dead_profiles: list[int] = []
    cache: dict[str, bool] = {}

    async def check(file_id: str) -> bool:
        if not file_id:
            return False
        if file_id in cache:
            return cache[file_id]
        try:
            alive = await is_alive(file_id)
        except Exception as e:
            # ВАЖНО: ошибка проверки - это НЕ «кружок мёртв». Таймаут,
            # лимит Telegram или обрыв сети раньше приводили к удалению
            # живых кружков и обнулению анкет. В сомнительных случаях
            # считаем кружок живым: пропустить мусор дешевле, чем снести
            # рабочую базу.
            logger.warning("Проверка file_id сорвалась (%s) — считаю живым", e)
            alive = True
        cache[file_id] = alive
        await asyncio.sleep(CHECK_DELAY)
        return alive

    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute("SELECT kruzhok_id, video_id FROM kruzhki")
        for kruzhok_id, video_id in await cur.fetchall():
            if not await check(video_id):
                dead_kruzhki.append(kruzhok_id)

        try:
            cur = await conn.execute(
                "SELECT user_id, video_note_id FROM users "
                "WHERE video_note_id IS NOT NULL"
            )
            for user_id, file_id in await cur.fetchall():
                if not await check(file_id):
                    dead_profiles.append(user_id)
        except Exception:
            # Колонки ещё нет — база не мигрирована, это не ошибка
            pass

    return dead_kruzhki, dead_profiles


# ==========================================================================
# ОЧИСТКА
# ==========================================================================

async def run_cleanup(
    is_alive: AliveChecker | None = None,
    drop_seed: bool = False,
    apply: bool = False,
) -> dict:
    """Чистит базу. При apply=False только считает, ничего не меняя.

    is_alive  — функция проверки file_id в Telegram. Если не передана,
                проверяются только формат file_id и структурный мусор.
    drop_seed — заодно удалить тестовые профили, созданные через /seed.

    Перед первым удалением делается копия базы: чистка необратима, а
    ошибиться в оценке «живости» file_id проще, чем кажется. Путь копии
    возвращается в ключе "_backup".
    """
    stats: dict[str, int] = {}
    backup: str | None = None

    dead_kruzhki: list[int] = []
    dead_profiles: list[int] = []

    if is_alive is not None:
        dead_kruzhki, dead_profiles = await find_dead_file_ids(is_alive)

    async with aiosqlite.connect(config.db_path) as conn:
        async def run(sql: str, args: tuple = ()) -> int:
            cur = await conn.execute(sql, args)
            return cur.rowcount or 0

        # 1. Кружки с заведомо неподходящим file_id (не video note)
        bad_sql = (
            "SELECT kruzhok_id FROM kruzhki "
            f"WHERE video_id IS NULL OR video_id NOT LIKE '{VIDEO_NOTE_PREFIX}%'"
        )
        cur = await conn.execute(bad_sql)
        bad_prefix = [row[0] for row in await cur.fetchall()]
        to_delete = sorted(set(dead_kruzhki) | set(bad_prefix))
        stats["dead_kruzhki"] = len(to_delete)

        # 2. Анкеты с мёртвым кружком
        cur = await conn.execute(
            "SELECT user_id FROM users WHERE video_note_id IS NOT NULL "
            f"AND video_note_id NOT LIKE '{VIDEO_NOTE_PREFIX}%'"
        )
        bad_profiles = [row[0] for row in await cur.fetchall()]
        profiles_to_reset = sorted(set(dead_profiles) | set(bad_profiles))
        stats["dead_profiles"] = len(profiles_to_reset)

        if not apply:
            # Только считаем структурный мусор и выходим
            report = await collect_report()
            stats["orphans"] = (
                report["orphan_views"]
                + report["orphan_reactions"]
                + report["orphan_anketa_views"]
                + report["orphan_likes"]
                + report["orphan_seen"]
            )
            stats["seed_users"] = report["seed_users"] if drop_seed else 0
            return stats

        # --- Применяем ---

        if to_delete or profiles_to_reset or drop_seed:
            backup = backup_db()

        if to_delete:
            marks = ",".join("?" * len(to_delete))
            await run(f"DELETE FROM kruzhki WHERE kruzhok_id IN ({marks})", tuple(to_delete))

        if profiles_to_reset:
            marks = ",".join("?" * len(profiles_to_reset))
            await run(
                f"UPDATE users SET video_note_id = NULL, anketa_done = 0 "
                f"WHERE user_id IN ({marks})",
                tuple(profiles_to_reset),
            )

        # 3. Тестовые профили из /seed
        if drop_seed:
            cur = await conn.execute("SELECT user_id FROM users WHERE is_seed = 1")
            seed_ids = [row[0] for row in await cur.fetchall()]
            stats["seed_users"] = len(seed_ids)
            if seed_ids:
                marks = ",".join("?" * len(seed_ids))
                await run(f"DELETE FROM kruzhki WHERE owner_id IN ({marks})", tuple(seed_ids))
                await run(f"DELETE FROM users WHERE user_id IN ({marks})", tuple(seed_ids))
        else:
            stats["seed_users"] = 0

        # 4. Структурный мусор
        orphans = 0
        orphans += await run(
            "DELETE FROM kruzhok_views "
            "WHERE kruzhok_id NOT IN (SELECT kruzhok_id FROM kruzhki)"
        )
        orphans += await run(
            "DELETE FROM reactions "
            "WHERE kruzhok_id NOT IN (SELECT kruzhok_id FROM kruzhki)"
        )
        orphans += await run(
            "DELETE FROM anketa_views "
            "WHERE target_id NOT IN (SELECT user_id FROM users) "
            "   OR viewer_id NOT IN (SELECT user_id FROM users)"
        )
        orphans += await run(
            "DELETE FROM author_reveals "
            "WHERE owner_id NOT IN (SELECT user_id FROM users)"
        )

        for sql in (
            "DELETE FROM dating_likes WHERE from_id NOT IN (SELECT user_id FROM users) "
            "   OR to_id NOT IN (SELECT user_id FROM users)",
            "DELETE FROM dating_seen WHERE target_id NOT IN (SELECT user_id FROM users) "
            "   OR viewer_id NOT IN (SELECT user_id FROM users)",
            "DELETE FROM dating_matches WHERE a_id NOT IN (SELECT user_id FROM users) "
            "   OR b_id NOT IN (SELECT user_id FROM users)",
        ):
            try:
                orphans += await run(sql)
            except Exception:
                pass  # таблиц знакомств может ещё не быть

        stats["orphans"] = orphans

        await conn.commit()

    # 5. Сжимаем файл базы отдельным подключением (VACUUM не любит транзакции)
    if apply:
        try:
            async with aiosqlite.connect(config.db_path) as conn:
                await conn.execute("VACUUM")
                await conn.commit()
            stats["vacuum"] = 1
        except Exception as e:
            logger.warning("VACUUM не выполнен: %s", e)
            stats["vacuum"] = 0

    stats["at"] = int(time.time())
    if backup:
        stats["_backup"] = backup

    return stats


# ==========================================================================
# СБРОС ПРОГРЕССА ЗАДАНИЙ
# ==========================================================================

# Таблицы, из которых складывается прогресс заданий. Статус задания нигде
# не хранится готовым числом - он каждый раз считается из этих записей
# (подписки на спонсоров, проверки ссылки в био, стрики, выданные награды).
TASK_TABLES = [
    ("user_tasks", "user_id"),
    ("sponsor_subscriptions", "user_id"),
    ("ref_bio_checks", "user_id"),
    ("user_streaks", "user_id"),
    ("streaks", "user_id"),
    ("daily_tasks", "user_id"),
]


async def reset_tasks(user_id: int | None = None) -> dict:
    """Обнуляет прогресс заданий.

    user_id=None — сбросить всем (чистый старт), иначе только одному.
    Нужно, когда база приехала с тестов: задания считаются выполненными,
    хотя пользователь их не делал.
    """
    removed: dict[str, int] = {}

    async with aiosqlite.connect(config.db_path) as conn:
        for table, column in TASK_TABLES:
            try:
                if user_id is None:
                    cur = await conn.execute(f"DELETE FROM {table}")
                else:
                    cur = await conn.execute(
                        f"DELETE FROM {table} WHERE {column} = ?", (user_id,)
                    )
                if cur.rowcount:
                    removed[table] = cur.rowcount
            except Exception:
                # Таблицы может не быть в этой версии базы - это нормально
                continue

        await conn.commit()

    logger.info("Сброшен прогресс заданий (%s): %s",
                user_id or "все пользователи", removed)
    return removed


async def tasks_report() -> dict:
    """Сколько записей о прогрессе заданий лежит в базе."""
    counts: dict[str, int] = {}

    async with aiosqlite.connect(config.db_path) as conn:
        for table, _ in TASK_TABLES:
            try:
                cur = await conn.execute(f"SELECT COUNT(*) FROM {table}")
                row = await cur.fetchone()
                if row and row[0]:
                    counts[table] = row[0]
            except Exception:
                continue

    return counts


# ==========================================================================
# ПОЛНЫЙ СБРОС БАЗЫ
# ==========================================================================

# Справочники, которые наполняет сам бот при запуске. Их чистить не нужно -
# иначе пропадут задания и товары магазина, а заново они не создадутся.
REFERENCE_TABLES = {"tasks", "shop_items"}


def backup_db() -> str | None:
    """Копирует файл базы рядом с оригиналом. Возвращает путь копии."""
    dst = f"{config.db_path}.backup-{time.strftime('%Y%m%d-%H%M%S')}"
    try:
        shutil.copy2(config.db_path, dst)
        logger.info("Резервная копия базы: %s", dst)
        return dst
    except Exception as e:
        logger.error("Не удалось создать резервную копию: %s", e)
        return None


async def wipe_all(keep_admins: bool = False) -> dict:
    """Удаляет ВСЕ пользовательские данные. Схема таблиц остаётся.

    keep_admins=True оставляет записи админов из ADMIN_IDS - удобно, чтобы
    не терять доступ к админ-панели и не запускать бота заново.

    Справочники (tasks, shop_items) не трогаем: бот наполняет их при старте,
    а повторно не создаёт.

    Перед очисткой сама делает копию базы: путь пишется в лог и
    возвращается в ключе "_backup".
    """
    removed: dict[str, int] = {}
    backup = backup_db()
    admin_ids = list(config.admin_ids) if keep_admins else []

    async with aiosqlite.connect(config.db_path) as conn:
        cur = await conn.execute(
            "SELECT name FROM sqlite_master "
            " WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
        tables = [row[0] for row in await cur.fetchall()]

        for table in tables:
            if table in REFERENCE_TABLES:
                continue

            try:
                if keep_admins and table == "users" and admin_ids:
                    marks = ",".join("?" * len(admin_ids))
                    cur = await conn.execute(
                        f"DELETE FROM users WHERE user_id NOT IN ({marks})",
                        tuple(admin_ids),
                    )
                else:
                    cur = await conn.execute(f"DELETE FROM {table}")

                if cur.rowcount:
                    removed[table] = cur.rowcount
            except Exception as e:
                logger.warning("Не удалось очистить %s: %s", table, e)

        # Сбрасываем счётчики AUTOINCREMENT, чтобы ID начинались с единицы
        try:
            await conn.execute("DELETE FROM sqlite_sequence")
        except Exception:
            pass

        await conn.commit()

    # VACUUM отдельным подключением: внутри транзакции он не работает
    try:
        async with aiosqlite.connect(config.db_path) as conn:
            await conn.execute("VACUUM")
            await conn.commit()
    except Exception as e:
        logger.warning("VACUUM не выполнен: %s", e)

    logger.warning(
        "БАЗА ОЧИЩЕНА (админы %s): %s",
        "сохранены" if keep_admins else "удалены", removed,
    )
    if backup:
        removed["_backup"] = backup
    return removed


def format_cleanup(stats: dict, applied: bool) -> str:
    """Итог очистки текстом."""
    head = "🧹 <b>Очистка выполнена</b>" if applied else "🔍 <b>Что будет удалено</b>"
    lines = [
        head,
        "",
        f"🎥 Мёртвых кружков: {stats.get('dead_kruzhki', 0)}",
        f"🪪 Анкет с нерабочим кружком: {stats.get('dead_profiles', 0)}",
        f"🗑 Мусорных записей: {stats.get('orphans', 0)}",
    ]
    if stats.get("seed_users"):
        lines.append(f"🧪 Тестовых профилей: {stats['seed_users']}")
    if not applied:
        lines += ["", "<i>Ничего не изменено — это предпросмотр.</i>"]
    return "\n".join(lines)