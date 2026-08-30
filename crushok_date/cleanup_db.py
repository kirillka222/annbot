#!/usr/bin/env python3
"""
cleanup_db.py — очистка базы из консоли.

Зачем: file_id в Telegram привязан к конкретному боту. Если база приехала
с другого токена, все сохранённые кружки мертвы — бот пытается их отправить
и пишет «Этот кружок повреждён». Скрипт находит такие записи и убирает их
вместе с накопившимся мусором.

Использование:

    python cleanup_db.py                  # только показать, что не так
    python cleanup_db.py --apply          # почистить
    python cleanup_db.py --apply --seed   # ещё и удалить тестовые /seed профили
    python cleanup_db.py --apply --fast   # без обращения к Telegram (быстро)

Полный сброс базы (чистый старт, удаляет ВСЕХ пользователей):

    python cleanup_db.py --reset                       # показать, что удалит
    python cleanup_db.py --reset --apply               # очистить
    python cleanup_db.py --reset --apply --keep-admins # оставить админов

По умолчанию каждый file_id проверяется через Telegram (bot.get_file).
Это единственный надёжный способ понять, живой он или нет, но на большой
базе занимает время: примерно 20 проверок в секунду.

ВАЖНО: перед запуском с --apply сделайте копию файла базы.
"""

import argparse
import asyncio
import shutil
import sys
import time

import maintenance
from config import config


async def build_checker():
    """Возвращает функцию проверки file_id через Telegram (или None)."""
    from aiogram import Bot
    from aiogram.exceptions import TelegramAPIError

    if not config.bot_token:
        print("⚠️  BOT_TOKEN не задан — проверка через Telegram пропущена.")
        return None, None

    bot = Bot(token=config.bot_token)

    async def is_alive(file_id: str) -> bool:
        try:
            await bot.get_file(file_id)
            return True
        except TelegramAPIError:
            return False

    return is_alive, bot


def backup_db() -> str:
    """Делает копию базы рядом с оригиналом."""
    dst = f"{config.db_path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(config.db_path, dst)
    return dst


async def full_reset(apply: bool, keep_admins: bool) -> int:
    """Полный сброс базы: чистый старт.

    Удаляет всех пользователей, анкеты, кружки, лайки, симпатии, просмотры,
    задания, покупки, премиум и бусты. Структура таблиц остаётся, справочники
    tasks и shop_items не трогаются - бот наполняет их только при первом
    запуске и повторно не создаёт.
    """
    import sqlite3

    conn = sqlite3.connect(config.db_path)
    try:
        tables = [
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master "
                " WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        counts = {}
        for table in tables:
            n = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if n:
                counts[table] = n
    finally:
        conn.close()

    if not counts:
        print("База уже пустая — чистить нечего.")
        return 0

    print("=== Сейчас в базе ===")
    for table, n in sorted(counts.items(), key=lambda x: -x[1]):
        mark = "  (останется — справочник)" if table in maintenance.REFERENCE_TABLES else ""
        print(f"  {table:<28} {n}{mark}")

    total = sum(
        n for t, n in counts.items() if t not in maintenance.REFERENCE_TABLES
    )
    print(f"\nБудет удалено записей: {total}")
    if keep_admins:
        print(f"Записи админов сохраняются: {sorted(config.admin_ids)}")

    if not apply:
        print("\nНичего не изменено. Добавьте --apply, чтобы очистить.")
        return 0

    print("\n⚠️  Убедитесь, что бот остановлен, иначе данные могут вернуться.")
    if input("Введите ОЧИСТИТЬ для подтверждения: ").strip() != "ОЧИСТИТЬ":
        print("Отменено.")
        return 1

    removed = await maintenance.wipe_all(keep_admins=keep_admins)
    backup = removed.pop("_backup", None)

    if backup:
        print(f"\nРезервная копия: {backup}")

    print("\n=== Удалено ===")
    for table, n in sorted(removed.items(), key=lambda x: -x[1]):
        print(f"  {table:<28} {n}")

    print("\n✅ Готово. Можно запускать бота.")
    return 0


async def main() -> int:
    parser = argparse.ArgumentParser(description="Очистка базы бота")
    parser.add_argument("--apply", action="store_true", help="применить изменения")
    parser.add_argument("--seed", action="store_true", help="удалить тестовые /seed профили")
    parser.add_argument("--fast", action="store_true", help="не проверять file_id через Telegram")
    parser.add_argument(
        "--reset", action="store_true",
        help="ПОЛНЫЙ сброс: удалить всех пользователей и все данные",
    )
    parser.add_argument(
        "--keep-admins", action="store_true",
        help="при --reset оставить записи админов",
    )
    args = parser.parse_args()

    if args.reset:
        return await full_reset(apply=args.apply, keep_admins=args.keep_admins)

    print(f"База: {config.db_path}\n")

    report = await maintenance.collect_report()
    print("=== Что сейчас в базе ===")
    print(maintenance.format_report(report))
    print()

    is_alive, bot = (None, None)
    if not args.fast:
        is_alive, bot = await build_checker()
        if is_alive:
            total = report["kruzhki"] + report["profiles"]
            print(f"Проверяю {total} file_id через Telegram, это займёт ~{total // 20 + 1} сек...\n")

    try:
        stats = await maintenance.run_cleanup(
            is_alive=is_alive, drop_seed=args.seed, apply=False
        )

        print("=== Найдено ===")
        print(f"  мёртвых кружков:            {stats.get('dead_kruzhki', 0)}")
        print(f"  анкет с нерабочим кружком:  {stats.get('dead_profiles', 0)}")
        print(f"  мусорных записей:           {stats.get('orphans', 0)}")
        if args.seed:
            print(f"  тестовых профилей:          {stats.get('seed_users', 0)}")
        print()

        if not args.apply:
            print("Ничего не изменено. Запустите с --apply, чтобы почистить.")
            return 0

        backup = backup_db()
        print(f"Копия базы: {backup}")

        stats = await maintenance.run_cleanup(
            is_alive=is_alive, drop_seed=args.seed, apply=True
        )

        print("\n=== Готово ===")
        print(f"  удалено кружков:      {stats.get('dead_kruzhki', 0)}")
        print(f"  сброшено анкет:       {stats.get('dead_profiles', 0)}")
        print(f"  удалено мусора:       {stats.get('orphans', 0)}")
        if args.seed:
            print(f"  удалено профилей:     {stats.get('seed_users', 0)}")
        print(f"  VACUUM:               {'да' if stats.get('vacuum') else 'нет'}")

        print("\n=== Стало ===")
        print(maintenance.format_report(await maintenance.collect_report()))
        return 0

    finally:
        if bot is not None:
            await bot.session.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))