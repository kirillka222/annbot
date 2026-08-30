#!/usr/bin/env python3
"""
Выгрузка ID пользователей бота в формате botstat.io.

Кладём файл рядом с main.py бота и запускаем:

    python export_ids.py

Скрипт сам находит базу так же, как это делает бот (DB_PATH / DATA_DIR из
.env), и пишет chats_ids.txt: один ID в строке, без заголовков и запятых.

Можно указать базу вручную:

    python export_ids.py /app/data/crushok.db
    python export_ids.py crushok.db --out my_ids.txt

Что попадает в файл:
  ✔ реальные пользователи Telegram
  ✘ посевные/тестовые анкеты (is_seed = 1, у них отрицательные user_id)
  ✘ нечисловой мусор и id <= 0

Забаненные В ФАЙЛ ПОПАДАЮТ: для botstat важно, что человек когда-то
запускал бота, а бан — это наше внутреннее решение. Если нужно иначе,
запустите с ключом --skip-banned.
"""

import argparse
import os
import sqlite3
import sys


def find_db(explicit: str | None) -> str:
    """Ищет базу там же, где её ищет сам бот."""
    if explicit:
        if not os.path.exists(explicit):
            # sqlite3.connect молча создаёт пустой файл, и дальше падает
            # непонятным "no such table: users" — лучше сказать прямо
            print(f"❌ Файл не найден: {explicit}")
            sys.exit(1)
        return explicit

    # .env читаем вручную, чтобы не тянуть зависимости
    env: dict[str, str] = {}
    if os.path.exists(".env"):
        with open(".env", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, _, value = line.partition("=")
                    env[key.strip()] = value.strip()

    raw = env.get("DB_PATH") or os.getenv("DB_PATH") or "crushok.db"
    data_dir = env.get("DATA_DIR") or os.getenv("DATA_DIR") or "/app/data"

    candidates = [
        raw if os.path.isabs(raw) else os.path.join(data_dir, os.path.basename(raw)),
        raw,
        os.path.basename(raw),
    ]
    for path in candidates:
        if os.path.exists(path):
            return path

    print("❌ Не нашёл базу. Проверенные пути:", *candidates, sep="\n   ")
    print("\nУкажите файл явно:  python export_ids.py /путь/к/crushok.db")
    sys.exit(1)


def has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})"))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("db", nargs="?", help="путь к .db (по умолчанию — как у бота)")
    parser.add_argument("--out", default="chats_ids.txt", help="куда сохранить список")
    parser.add_argument("--skip-banned", action="store_true", help="не включать забаненных")
    args = parser.parse_args()

    db_path = find_db(args.db)
    conn = sqlite3.connect(db_path)

    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "users" not in tables:
        print(f"❌ В {db_path} нет таблицы users — это не база бота.")
        sys.exit(1)

    # Фильтры собираем по факту: в старых базах колонок is_seed/banned нет
    where = ["user_id > 0"]
    if has_column(conn, "users", "is_seed"):
        where.append("COALESCE(is_seed, 0) = 0")
    if args.skip_banned and has_column(conn, "users", "banned"):
        where.append("COALESCE(banned, 0) = 0")

    order = "created_at" if has_column(conn, "users", "created_at") else "user_id"
    query = f"SELECT user_id FROM users WHERE {' AND '.join(where)} ORDER BY {order}"

    ids: list[int] = []
    seen: set[int] = set()
    for (user_id,) in conn.execute(query):
        if user_id not in seen:
            seen.add(user_id)
            ids.append(user_id)

    total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    conn.close()

    if not ids:
        print(f"❌ В базе {db_path} не нашлось ни одного реального ID.")
        sys.exit(1)

    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n".join(str(i) for i in ids) + "\n")

    print(f"📂 База:      {db_path}")
    print(f"👥 В таблице: {total}")
    print(f"✅ Выгружено: {len(ids)} ID -> {os.path.abspath(args.out)}")
    print(f"   (отсеяно {total - len(ids)}: тестовые анкеты и служебные записи)")
    print("\nЭтот файл и отправляйте в botstat.")


if __name__ == "__main__":
    main()
