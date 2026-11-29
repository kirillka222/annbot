import asyncio
import os
import logging
import sys
from typing import NoReturn

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import ErrorEvent, PreCheckoutQuery, Message, SuccessfulPayment

import dating_db
import db
import economy
from profile_visibility import monitor_blocked_cards
from config import config
from handlers import (
    admin, browse, common, dating, managed_profiles, premium, premium_broadcast, profile, shop, tasks,
)
from logging_middleware import (
    BanMiddleware,
    LoggingMiddleware,
    SubscriptionGateMiddleware,
)

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("bot.log", encoding="utf-8")
    ]
)
logger = logging.getLogger(__name__)


async def setup_bot() -> Bot:
    """Создает и настраивает экземпляр бота."""
    if not config.bot_token:
        raise ValueError("BOT_TOKEN не задан. Проверьте файл .env")

    return Bot(
        token=config.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def setup_dispatcher() -> Dispatcher:
    """Создает и настраивает диспетчер с роутерами."""
    dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation())

    # Подключаем middleware для логирования
    dp.update.outer_middleware(LoggingMiddleware())

    # Бан: забаненный не должен доходить ни до одного хендлера.
    # Ставится ПЕРЕД проверкой подписки — незачем предлагать подписаться
    # тому, кому вход всё равно закрыт.
    dp.update.outer_middleware(BanMiddleware())

    # Middleware обязательной подписки: пока пользователь не подписался,
    # ни одна кнопка и ни одно сообщение до хендлеров не доходит.
    dp.update.outer_middleware(SubscriptionGateMiddleware())

    # Регистрируем все роутеры.
    # Команды администратора и точные пункты меню раньше catch-all FSM.
    # Сериализация обновлений одного пользователя защищает от двойных нажатий.
    routers = [
        admin.router,
        premium_broadcast.router,
        managed_profiles.router,
        dating.admin_commands,
        tasks.router,
        # Оплата Premium должна обрабатываться до мастера анкеты и магазина монет.
        premium.router,
        dating.router,
        common.router,
        profile.router,
        browse.router,
        shop.router,
    ]

    for router in routers:
        dp.include_router(router)

    logger.info("Зарегистрированы роутеры: %s", [r.name for r in dp.sub_routers])
    return dp


async def global_error_handler(event: ErrorEvent) -> bool:
    """Глобальный обработчик всех необработанных исключений."""
    logger.exception(
        "‼️ КРИТИЧЕСКАЯ ОШИБКА в хендлере при обработке update_id=%s: %s",
        event.update.update_id,
        event.exception,
        exc_info=event.exception,
    )
    return True


async def pre_checkout_handler(query: PreCheckoutQuery) -> None:
    """Обработчик предварительной проверки оплаты."""
    await query.answer(ok=True)


async def successful_payment_handler(message: Message) -> None:
    """Обработчик успешной оплаты."""
    user_id = message.from_user.id

    # Получаем данные из payload
    payload = message.successful_payment.invoice_payload
    parts = payload.split("_")

    pack = 10
    if len(parts) >= 3 and parts[2].isdigit():
        pack = int(parts[2])

    # Начисляем монеты пользователю
    await db.add_coins(user_id, pack)
    balance = await db.get_balance(user_id)

    await message.answer(
        f"✅ <b>Оплата прошла успешно!</b>\n\n"
        f"Начислено: {pack} монет\n"
        f"💰 Баланс: {balance} монет\n\n"
        f"Спасибо за покупку! Продолжайте просматривать кружки! 🎉"
    )

    # Показываем магазин через пару секунд
    await asyncio.sleep(2)
    await shop.show_shop(message)


async def start_notification_task(bot: Bot) -> None:
    """Запускает фоновую задачу для уведомлений о новых кружках."""
    if not config.circle_notifications:
        logger.info(
            "Рассылка о новых кружках выключена (CIRCLE_NOTIFICATIONS=False)"
        )
        return
    try:
        from handlers.browse import send_new_circle_notifications
        asyncio.create_task(send_new_circle_notifications(bot))
        logger.info("✅ Фоновая задача уведомлений запущена")
    except Exception as e:
        logger.error(f"❌ Не удалось запустить задачу уведомлений: {e}")


async def engagement_loop(bot: Bot) -> None:
    """Раз в 30 минут решает, кого вернуть в бота.

    Два вида сообщений, оба с кнопкой:
      • напоминание о непросмотренных лайках (LIKES_DIGEST_HOURS);
      • зазывающее «там кое-что интересное» с кнопкой «Глянуть»
        (TEASER_HOURS).

    Проверяем чаще, чем сам интервал: иначе после перезапуска пришлось бы
    ждать полный цикл. Кому и когда писать, решают сами функции по отметкам
    в базе, так что лишних сообщений не будет.
    """
    from handlers.dating import likes_digest_tick, teaser_tick, top_finish_tick

    # Небольшая пауза после запуска: даём боту прогреться
    await asyncio.sleep(60)

    while True:
        try:
            await likes_digest_tick(bot)
        except Exception as e:
            logger.error(f"Ошибка напоминаний о лайках: {e}")

        try:
            await teaser_tick(bot)
        except Exception as e:
            logger.error(f"Ошибка зазывающих сообщений: {e}")

        # Итоги топа недели: функция сама проверит, не подводили ли их уже
        try:
            await top_finish_tick(bot)
        except Exception as e:
            logger.error(f"Ошибка подведения итогов топа: {e}")

        await asyncio.sleep(1800)


async def start_engagement_task(bot: Bot) -> None:
    """Запускает возвращающие рассылки."""
    if config.likes_digest_hours <= 0 and config.teaser_hours <= 0:
        logger.info("Возвращающие рассылки выключены")
        return

    asyncio.create_task(engagement_loop(bot))
    logger.info(
        "✅ Возвращающие рассылки запущены (лайки: %s ч · зазывы: %s ч)",
        config.likes_digest_hours or "выкл",
        config.teaser_hours or "выкл",
    )


async def graceful_shutdown(bot: Bot, dp: Dispatcher) -> None:
    """Корректное завершение работы бота."""
    logger.info("Начинаю корректное завершение работы...")
    try:
        await dp.storage.close()
        await bot.session.close()
        logger.info("Бот успешно остановлен")
    except Exception as e:
        logger.error(f"Ошибка при завершении работы: {e}", exc_info=True)


def acquire_single_instance_lock() -> object | None:
    """Не даёт запустить второго бота на той же базе.

    Две копии — источник самых непонятных багов: они делят токен, поэтому
    апдейты уходят то одной, то другой, и на один и тот же запрос приходят
    разные ответы. Именно так «пропадают и возвращаются» данные.

    Блокировка снимается сама при завершении процесса, даже аварийном.
    """
    import fcntl

    lock_path = f"{config.db_path}.lock"

    try:
        handle = open(lock_path, "w")
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        handle.write(str(os.getpid()))
        handle.flush()
        return handle
    except BlockingIOError:
        logger.error(
            "❌ Бот уже запущен на этой базе (%s).\n"
            "   Второй экземпляр приведёт к конфликту: остановите первый "
            "и запустите заново.", config.db_path,
        )
        return None
    except Exception as e:
        # Windows или необычная файловая система — работаем без блокировки
        logger.warning("Блокировка запуска недоступна: %s", e)
        return "skip"


async def log_database_state() -> None:
    """Пишет в лог, с каким файлом базы работаем и что в нём лежит.

    Нужно, чтобы сразу видеть подмену файла: если путь вдруг другой,
    цифры не сойдутся с ожидаемыми.
    """
    import aiosqlite

    try:
        size = os.path.getsize(config.db_path) // 1024
    except OSError:
        size = 0

    logger.info("📂 База: %s (%s КБ)", config.db_path, size)

    try:
        async with aiosqlite.connect(config.db_path) as conn:
            for table, label in (
                ("users", "пользователей"),
                ("kruzhki", "кружков"),
            ):
                try:
                    cur = await conn.execute(f"SELECT COUNT(*) FROM {table}")
                    row = await cur.fetchone()
                    logger.info("   %s: %s", label, row[0] if row else 0)
                except Exception:
                    pass

            cur = await conn.execute(
                "SELECT COUNT(*) FROM users WHERE anketa_done = 1 "
                "AND (video_note_id IS NOT NULL OR dating_photo_id IS NOT NULL OR dating_video_id IS NOT NULL)"
            )
            row = await cur.fetchone()
            logger.info("   анкет с фото, видео или кружком: %s", row[0] if row else 0)
    except Exception as e:
        logger.warning("Не удалось прочитать состояние базы: %s", e)


async def main() -> None:
    """Основная функция запуска бота."""
    logger.info("=" * 60)
    logger.info("🚀 ЗАПУСК CRUSHOK_BOT")
    logger.info("=" * 60)

    bot = None
    dp = None
    background_tasks = []

    lock = acquire_single_instance_lock()
    if lock is None:
        return

    try:
        logger.info("Инициализация базы данных...")
        await db.tune_database()
        await db.init_db()
        await dating_db.init_dating_db()
        await economy.init_economy_db()
        logger.info("База данных успешно инициализирована")
        await log_database_state()

        bot = await setup_bot()
        dp = setup_dispatcher()

        # Глобальный обработчик ошибок
        dp.error(global_error_handler)

        # Обработчики платежей
        dp.pre_checkout_query(pre_checkout_handler)
        dp.message(F.successful_payment, successful_payment_handler)

        # Проверяем премиум-эмодзи: один неверный ID роняет всё сообщение,
        # поэтому лучше узнать о нём при старте, а не в чате пользователя
        try:
            from handlers.dating import validate_premium_emoji

            await validate_premium_emoji(bot)
        except Exception as e:
            logger.warning(f"Проверка премиум-эмодзи пропущена: {e}")

        # Запускаем фоновые задачи
        await start_notification_task(bot)
        await start_engagement_task(bot)

        logger.info("Удаление вебхука...")
        await bot.delete_webhook(drop_pending_updates=True)

        logger.info("✅ Бот успешно запущен и готов к работе!")
        logger.info("Начинаю polling...")

        background_tasks = [
            asyncio.create_task(tasks.monitor_referral_bios(bot, dp)),
            asyncio.create_task(monitor_blocked_cards(bot)),
        ]
        await dp.start_polling(bot, close_bot_session=False)

    except KeyboardInterrupt:
        logger.info("⏹️ Получен сигнал остановки (Ctrl+C)")
    except Exception as e:
        logger.critical(f"❌ КРИТИЧЕСКАЯ ОШИБКА при запуске бота: {e}", exc_info=True)
        raise
    finally:
        for task in background_tasks:
            task.cancel()
        await asyncio.gather(*background_tasks, return_exceptions=True)
        if bot or dp:
            await graceful_shutdown(bot, dp)
        logger.info("👋 Работа бота завершена")


def run_bot() -> NoReturn:
    """Точка входа для запуска бота с обработкой ошибок."""
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Бот остановлен пользователем")
        sys.exit(0)
    except Exception as e:
        logger.critical(f"Фатальная ошибка: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    run_bot()
